"""Koordinátor integrácie Magna iPortál."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
import logging

from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import async_add_external_statistics
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import EnergyConverter

from .api import MagnaApi, MagnaAuthError, MagnaError, kind_for_label, point_code, slug
from .models import (
    MagnaMonth,
    MagnaPoint,
    month_from_dict,
    month_to_dict,
    point_from_dict,
    point_to_dict,
)
from .const import (
    CONF_ANCHOR_KWH,
    CONF_ANCHOR_MONTH,
    DOMAIN,
    GRANULARITY_DAY,
    HISTORY_MONTHS_FIRST_RUN,
    STORAGE_VERSION,
    HISTORY_MONTHS_REFRESH,
    INTERVAL_MONTH,
    KIND_BANK_RETURN,
    KIND_CONSUMPTION,
    KIND_NAMES,
    KIND_SURPLUS,
    STAT_ID_BAND_TEMPLATE,
    STAT_ID_TEMPLATE,
    UNIT_KWH,
    UPDATE_INTERVAL_HOURS,
)

_LOGGER = logging.getLogger(__name__)


@dataclass
class MagnaData:
    """Stav integrácie."""

    points: list[MagnaPoint] = field(default_factory=list)
    months: dict[str, dict[date, MagnaMonth]] = field(default_factory=dict)
    anchor_kwh: float | None = None
    anchor_month: date | None = None
    # False, kym nie je stiahnuty cely rad od ukotvenia (studeny start bez
    # cache): zostatok by z neuplneho radu vysiel zle, tak sa nezobrazuje.
    history_complete: bool = True

    @property
    def kinds(self) -> set[str]:
        """Druhy, ktoré na účte skutočne existujú.

        Väčšina zákazníkov Magny požičovňu nemá, takže senzory pre ňu nemá
        zmysel vytvárať -- inak by natrvalo viseli na `unknown`.
        """
        return {p.kind for p in self.points}

    def newest(self, kind: str) -> MagnaMonth | None:
        """Najnovší mesiac s dátami.

        Priebehy požičovne pribúdajú až pri fakturácii, takže „najnovší
        s dátami" nie je to isté ako „tento mesiac" -- a senzor musí povedať,
        za ktorý mesiac hodnota platí.
        """
        mesiace = self.months.get(kind) or {}
        for m in sorted(mesiace, reverse=True):
            if mesiace[m].has_data:
                return mesiace[m]
        return None

    def balance(self) -> float | None:
        """ODHAD zostatku požičovne = ukotvenie + prebytok − vrátené.

        Nedrží sa tu žiadny stav: pri každom refreshi sa celý rad prepočíta
        z toho, čo povie portál. Ukotvenie je jediné číslo zvonku, lebo saldo
        portál nezverejňuje -- vie sa z neho vyčítať len mesačný tok.

        Počítajú sa len mesiace, kde majú dáta OBA toky. Bežiaci mesiac má
        prebytok a nulové výbery (tie pribudnú až pri fakturácii), takže by
        zostatok umelo nafúkol.

        PRECO ODHAD: faktúra banká „Požičané množstvo (pri kladných spotových
        cenách)", nie „Dodané prebytky". Prebytok dodaný v hodinách so záporným
        spotom sa NEBANKÁ. Overené na faktúre za 08/2026 do centa:
            1 516,76 + 1 229,10 − 601,00 = 2 144,87  (sedí)
            1 516,76 + 1 297,54 − 601,00 = 2 213,30  (o 68,43 viac)
        Portál pritom zverejňuje len dodaný prebytok (1 297,54), požičané
        množstvo je iba na faktúre. Odhad preto **rastie rýchlejšie než
        skutočnosť** -- v auguste o 68,44 kWh, teda 5,3 % prebytku. Preto sa
        oplatí ukotvenie po každej faktúre prepísať.
        """
        if (
            self.anchor_kwh is None
            or self.anchor_month is None
            or not self.history_complete
        ):
            return None
        vklady = self.months.get(KIND_SURPLUS) or {}
        vybery = self.months.get(KIND_BANK_RETURN) or {}
        zostatok = self.anchor_kwh
        for m in sorted(vklady):
            if m <= self.anchor_month or m not in vybery:
                continue
            if not (vklady[m].has_data and vybery[m].has_data):
                continue
            zostatok += (vklady[m].total or 0.0) - (vybery[m].total or 0.0)
        return round(zostatok, 2)

    def balance_months(self) -> list[date]:
        """Mesiace, ktoré do zostatku vstúpili -- kvôli atribútu senzora."""
        if self.anchor_month is None:
            return []
        vklady = self.months.get(KIND_SURPLUS) or {}
        vybery = self.months.get(KIND_BANK_RETURN) or {}
        return [
            m
            for m in sorted(vklady)
            if m > self.anchor_month
            and m in vybery
            and vklady[m].has_data
            and vybery[m].has_data
        ]

    def unbilled_months(self) -> list[date]:
        """Mesiace po ukotvení, ktoré ešte nie sú vyfakturované.

        Majú spotrebu alebo prebytok, ale ešte nie výbery z požičovne -- tie
        pribudnú až pri faktúre. Typicky bežiaci mesiac a prvých ~10 dní
        nasledujúceho aj ten predošlý.
        """
        if self.anchor_month is None:
            return []
        zapocitane = set(self.balance_months())
        vklady = self.months.get(KIND_SURPLUS) or {}
        spotreba = self.months.get(KIND_CONSUMPTION) or {}
        return [
            m
            for m in sorted(set(vklady) | set(spotreba))
            if m > self.anchor_month
            and m not in zapocitane
            and (
                (m in vklady and vklady[m].has_data)
                or (m in spotreba and spotreba[m].has_data)
            )
        ]

    def balance_running(self) -> float | None:
        """PRIEBEŽNÝ odhad zostatku = balance() + nevyfakturované mesiace.

        Za nevyfakturovaný mesiac sa ráta prebytok − spotreba: kým je v banke
        kredit, vráti sa z nej celá spotreba (faktúra 08/2026: spotreba 601,00
        = vrátené 601,00). Bez toho by zostatok celý bežiaci mesiac stál a na
        začiatku mesiaca by vypadol aj ten predošlý, kým nepríde faktúra --
        v zime je to skok o stovky kWh.

        Môže vyjsť záporne. Banka taká byť nemôže, ale záporné číslo je tu
        užitočné: je to odhad, koľko sa už muselo dokúpiť za pásmové ceny.
        """
        zostatok = self.balance()
        if zostatok is None:
            return None
        vklady = self.months.get(KIND_SURPLUS) or {}
        spotreba = self.months.get(KIND_CONSUMPTION) or {}
        for m in self.unbilled_months():
            dnu = vklady[m].total if m in vklady else None
            von = spotreba[m].total if m in spotreba else None
            zostatok += (dnu or 0.0) - (von or 0.0)
        return round(zostatok, 2)

    def net_change(self) -> tuple[date, float] | None:
        """Zmena požičovne za posledný mesiac, kde majú dáta OBA toky.

        Stačiť vklady nemôže: výbery z požičovne pribúdajú až pri fakturácii,
        takže bežiaci mesiac má vklady a nulové výbery -- a zmena by vyšla ako
        celý prebytok, čo je nezmysel.
        """
        vklady = self.months.get(KIND_SURPLUS) or {}
        vybery = self.months.get(KIND_BANK_RETURN) or {}
        spolocne = [
            m
            for m in vklady
            if m in vybery and vklady[m].has_data and vybery[m].has_data
        ]
        if not spolocne:
            return None
        m = max(spolocne)
        return m, round((vklady[m].total or 0.0) - (vybery[m].total or 0.0), 2)


def _first_of_month(value: date) -> date:
    return value.replace(day=1)


def _month_back(value: date, count: int) -> date:
    """`count` mesiacov dozadu od prvého dňa mesiaca."""
    y, m = value.year, value.month - count
    while m <= 0:
        m += 12
        y -= 1
    return date(y, m, 1)


def _build_statistics(daily: dict[date, float]) -> list[StatisticData]:
    """Kumulatívny rad; recorder prepíše body s rovnakým časom, takže import
    je idempotentný a môže sa opakovať pri každom update."""
    out: list[StatisticData] = []
    total = 0.0
    for day in sorted(daily):
        total += daily[day]
        out.append(
            StatisticData(
                start=dt_util.start_of_local_day(day),
                state=round(daily[day], 4),
                sum=round(total, 4),
            )
        )
    return out


class MagnaCoordinator(DataUpdateCoordinator[MagnaData]):
    """Sťahuje mesačné dáta a plní dlhodobé štatistiky."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        api: MagnaApi,
        code: str,
        label: str,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN} {code}",
            update_interval=timedelta(hours=UPDATE_INTERVAL_HOURS),
            config_entry=entry,
        )
        self.api = api
        self.point_code = code
        self.point_label = label
        self._points: list[MagnaPoint] | None = None
        self._store: Store[dict] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}"
        )
        # Najstarsi mesiac, po ktory sa uz uspesne presiel plny (spatny) beh.
        self._complete_from: date | None = None
        self._cached_points: list[MagnaPoint] = []
        # True len pocas behu, ktory ma dotiahnut aj starsie chybajuce mesiace.
        self._full = False
        # Stiahnute mesiace sa drzia medzi refreshmi. Bezny refresh tiahne len
        # posledne dva (starsie sa uz nemenia, okrem doplnenia pozicovne pri
        # fakturacii), ale zostatok potrebuje cely rad od ukotvenia.
        self._months: dict[str, dict[date, MagnaMonth]] = {}

    async def _async_points(self) -> list[MagnaPoint]:
        """Zvolené odberné miesto + sprievodné rady účtu.

        Požičovňa a prebytok výroby nie sú samostatné odberné miesta, ale rady
        viazané na účet. Berieme ich teda vždy, ak existujú; zo skutočných
        odberných miest berieme len to, ktoré si užívateľ vybral -- inak by sa
        pri viacerých miestach navzájom prepisovali.
        """
        if self._points is not None:
            return self._points
        vsetky = [
            MagnaPoint(
                label=label, kind=kind_for_label(label), eic=eic, code=point_code(label)
            )
            for eic, label in await self.api.async_points()
        ]
        vybrane = [
            p
            for p in vsetky
            if p.kind != KIND_CONSUMPTION or p.code == self.point_code
        ]
        if not any(p.kind == KIND_CONSUMPTION for p in vybrane):
            raise MagnaError(
                f"odberné miesto {self.point_label} sa na účte už nenachádza"
            )
        self._points = vybrane
        for p in vybrane:
            _LOGGER.debug("miesto eic=%s kind=%s kód=%s", p.eic, p.kind, p.code)
        return vybrane

    def _anchor(self) -> tuple[float | None, date | None]:
        """Ukotvenie z options; prazdne, kym ho uzivatel nezada."""
        options = (self.config_entry.options if self.config_entry else None) or {}
        kwh = options.get(CONF_ANCHOR_KWH)
        raw = options.get(CONF_ANCHOR_MONTH)
        if kwh is None or not raw:
            return None, None
        try:
            mesiac = datetime.fromisoformat(str(raw)).date().replace(day=1)
        except ValueError:
            _LOGGER.warning("neplatný mesiac ukotvenia: %s", raw)
            return None, None
        return float(kwh), mesiac

    async def async_load_cache(self) -> bool:
        """Nacita mesiace z disku. True, ak cache staci na okamzity start.

        Poskodena alebo cudzia cache sa ticho zahodi -- v najhorsom pripade
        sa rad stiahne odznova.
        """
        try:
            stored = await self._store.async_load()
            if not stored:
                return False
            points = [point_from_dict(p) for p in stored.get("points") or []]
            months = {
                kind: {
                    date.fromisoformat(k): month_from_dict(v)
                    for k, v in by_month.items()
                }
                for kind, by_month in (stored.get("months") or {}).items()
            }
            complete_from = stored.get("complete_from")
            complete_from = date.fromisoformat(complete_from) if complete_from else None
        except (KeyError, TypeError, ValueError, AttributeError) as err:
            _LOGGER.warning("cache sa nepodarilo nacitat, stiahne sa odznova: %s", err)
            return False
        if not any(p.kind == KIND_CONSUMPTION and p.code == self.point_code for p in points):
            return False
        self._cached_points = points
        self._months = months
        self._complete_from = complete_from
        return True

    def cached_data(self) -> MagnaData:
        """MagnaData postavene len z cache, bez siete."""
        kotva_kwh, kotva_mesiac = self._anchor()
        return MagnaData(
            points=list(self._cached_points),
            months={k: dict(v) for k, v in self._months.items()},
            anchor_kwh=kotva_kwh,
            anchor_month=kotva_mesiac,
            history_complete=self._is_complete(self._required_months(kotva_mesiac)),
        )

    def _store_payload(self) -> dict:
        return {
            "complete_from": self._complete_from.isoformat()
            if self._complete_from
            else None,
            "points": [point_to_dict(p) for p in (self._points or [])],
            "months": {
                kind: {m.isoformat(): month_to_dict(v) for m, v in by_month.items()}
                for kind, by_month in self._months.items()
            },
        }

    def _required_months(self, kotva_mesiac: date | None) -> list[date]:
        """Mesiace, ktore treba mat (od najnovsieho), aby sedel zostatok."""
        dnes = dt_util.now().date()
        pocet = HISTORY_MONTHS_FIRST_RUN
        if kotva_mesiac is not None:
            # Zostatok sa sklada od ukotvenia, takze treba dotiahnut az po ten
            # mesiac, aj keby bol starsi.
            od_kotvy = (dnes.year - kotva_mesiac.year) * 12 + (
                dnes.month - kotva_mesiac.month
            )
            pocet = max(pocet, od_kotvy + 1)
        return [_month_back(_first_of_month(dnes), i) for i in range(pocet)]

    def _is_complete(self, required: list[date]) -> bool:
        return self._complete_from is not None and self._complete_from <= required[-1]

    async def async_refresh_full(self) -> None:
        """Refresh vratane starsich, ešte nestiahnutych mesiacov.

        Spusta sa na pozadi po nastaveni integracie, aby start HA nečakal na
        desiatky pomalych poziadaviek.
        """
        self._full = True
        try:
            await self.async_refresh()
        finally:
            self._full = False

    async def _async_update_data(self) -> MagnaData:
        kotva_kwh, kotva_mesiac = self._anchor()
        required = self._required_months(kotva_mesiac)
        recent = required[:HISTORY_MONTHS_REFRESH]
        try:
            points = await self._async_points()
            for point in points:
                ma = self._months.setdefault(point.kind, {})
                mesiace = list(recent)
                if self._full:
                    mesiace += [m for m in required[HISTORY_MONTHS_REFRESH:] if m not in ma]
                for mesiac in mesiace:
                    try:
                        raw = await self.api.async_load(
                            mesiac.isoformat(),
                            point.label,
                            point.eic,
                            interval=INTERVAL_MONTH,
                            granularity=GRANULARITY_DAY,
                        )
                    except MagnaError as err:
                        # Jeden chýbajúci mesiac nemá zhodiť celý update --
                        # portál pre staršie obdobia vracia prázdno.
                        _LOGGER.debug(
                            "mesiac %s pre %s sa nestiahol: %s", mesiac, point.kind, err
                        )
                        continue
                    ma[mesiac] = self._parse_month(mesiac, raw)
                    # Priebezne, nech sa pri restarte uprostred stahovania
                    # nestrati to, co uz mame.
                    self._store.async_delay_save(self._store_payload, 30)
        except MagnaAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except MagnaError as err:
            raise UpdateFailed(str(err)) from err

        if self._full and (
            self._complete_from is None or required[-1] < self._complete_from
        ):
            self._complete_from = required[-1]

        data = MagnaData(
            points=points,
            months={k: dict(v) for k, v in self._months.items()},
            anchor_kwh=kotva_kwh,
            anchor_month=kotva_mesiac,
            history_complete=self._is_complete(required),
        )
        self._store.async_delay_save(self._store_payload, 30)
        # Statistiky su kumulativne od prveho dna v rade, takze z neuplneho
        # radu sa neimportuju -- prepisali by spravne sumy.
        if data.history_complete:
            self._import_statistics(data)
        return data

    @staticmethod
    def _parse_month(mesiac: date, raw: dict) -> MagnaMonth:
        summary = raw["summary"]
        # Prvý deň okna berieme z params, ktoré portál vracia -- indexy v sérii
        # sú relatívne k nemu, nie k dátumu, ktorý sme poslali.
        zac = (raw.get("params") or {}).get("dateFrom")
        try:
            prvy = datetime.fromisoformat(zac).date() if zac else mesiac
        except (TypeError, ValueError):
            prvy = mesiac
        out = MagnaMonth(
            month=mesiac,
            total=summary.get("total"),
            cost=summary.get("cost"),
            cost_label=(summary.get("labels") or {}).get("cost"),
            bands=dict(summary.get("bands") or {}),
        )
        for nazov, series in (raw.get("series") or {}).items():
            po_dnoch: dict[date, float] = {}
            for index, value in series:
                try:
                    den = prvy + timedelta(days=int(index) - 1)
                except (TypeError, ValueError, OverflowError):
                    continue
                if den.month == prvy.month:
                    po_dnoch[den] = po_dnoch.get(den, 0.0) + value
            if po_dnoch:
                out.daily[nazov] = po_dnoch
        return out

    def _import_statistics(self, data: MagnaData) -> None:
        """Zapíše denné rady ako external statistics.

        Rady sa musia najprv poskladať cez VSETKY stiahnuté mesiace a až potom
        importovať -- `_build_statistics` počíta kumulatívny súčet od nuly,
        takže import po jednotlivých mesiacoch by ho zakaždým reštartoval
        a súčty by boli nezmysel.

        Zámerne sa tu nepočíta zostatok požičovne -- recorder si kumulatívny
        súčet vedie sám, takže saldo je potom len rozdiel dvoch súčtov plus
        ukotvenie z faktúry. Menej vlastnej logiky, ktorá sa môže rozísť.
        """
        for point in data.points:
            mesiace = data.months.get(point.kind) or {}
            celkom: dict[date, float] = {}
            po_pasmach: dict[str, dict[date, float]] = {}
            for mesiac in sorted(mesiace):
                for nazov, po_dnoch in mesiace[mesiac].daily.items():
                    ciel = po_pasmach.setdefault(nazov, {})
                    for den, value in po_dnoch.items():
                        ciel[den] = ciel.get(den, 0.0) + value
                        celkom[den] = celkom.get(den, 0.0) + value

            nazov_miesta = KIND_NAMES.get(point.kind, point.kind)
            if celkom:
                self._add(
                    STAT_ID_TEMPLATE.format(code=point.code),
                    f"Magna {nazov_miesta}",
                    celkom,
                )
            # Pri jedinej serii je pasmova statistika kopia celkovej a jej nazov
            # je aj tak len nahradny ("seria 1") -- prebytok vyroby portal po
            # pasmach nerozpisuje.
            if len(po_pasmach) > 1:
                for nazov, po_dnoch in po_pasmach.items():
                    self._add(
                        STAT_ID_BAND_TEMPLATE.format(code=point.code, band=slug(nazov)),
                        f"Magna {nazov_miesta} – {nazov}",
                        po_dnoch,
                    )

    def _add(self, statistic_id: str, name: str, daily: dict[date, float]) -> None:
        statistics = _build_statistics(daily)
        if not statistics:
            return
        metadata = StatisticMetaData(
            mean_type=StatisticMeanType.NONE,
            has_sum=True,
            name=name,
            source=DOMAIN,
            statistic_id=statistic_id,
            unit_of_measurement=UNIT_KWH,
            unit_class=EnergyConverter.UNIT_CLASS,
        )
        async_add_external_statistics(self.hass, metadata, statistics)
