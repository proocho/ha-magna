# Magna iPortál – elektrina a požičovňa (Home Assistant)

<img src="https://raw.githubusercontent.com/proocho/ha-magna/main/custom_components/magna/brand/logo.png" alt="Magna iPortál" width="280">

[![hacs][hacs-badge]][hacs-url]
[![release][release-badge]][release-url]

[![Otvor v HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=proocho&repository=ha-magna&category=integration)

Custom integrácia pre Home Assistant, ktorá číta dáta zo zákazníckeho portálu
**MAGNA ENERGIA** ([iportal.magna-energia.sk](https://iportal.magna-energia.sk/)):
spotrebu po tarifných pásmach, prebytok výroby a hlavne **požičovňu elektriny**
– teda virtuálnu batériu, do ktorej sa banká prebytok z fotovoltiky.

Dáta pochádzajú z **fakturačného IMS meradla**, nie zo striedača. Sú teda
nezávislé od akejkoľvek FVE integrácie a je to presne to, podľa čoho dodávateľ
fakturuje.

## Čo integrácia dáva

**Senzory** (vždy za najnovší mesiac, ktorý má dáta – mesiac je v atribúte
`mesiac`, rozpad po pásmach v ďalších atribútoch):

| senzor | jednotka | kedy vznikne |
|---|---|---|
| Spotreba za mesiac | kWh | vždy |
| Náklady v 4T za mesiac | EUR | vždy |
| Prebytok výroby za mesiac | kWh | len s fotovoltikou |
| Vrátené z požičovne za mesiac | kWh | len s požičovňou |
| Zmena požičovne za mesiac | kWh | len s požičovňou |

Senzory pre požičovňu a prebytok sa vytvoria, **len ak tie odberné miesta na
účte naozaj sú**. Väčšina zákazníkov ich nemá a natrvalo prázdne senzory sú
horšie než žiadne.

**Viac odberných miest:** pri pridávaní si vyberieš, ktoré chceš sledovať.
Ďalšie pridáš ako samostatnú integráciu – každé má vlastné zariadenie aj
vlastné štatistiky.

> **Pozor na „Náklady v 4T".** Portál toto číslo počíta každému, aj tomu, kto
> štvortarif nemá – vtedy je to hypotetické „koľko by si platil, keby si
> prešiel". Doslovný popis z portálu je v atribúte `popis`. Spotreba v kWh je
> v oboch pohľadoch rovnaká, líši sa len rozpad a cena.

**Dlhodobé štatistiky** (`external statistics`) – denné rady pre každé odberné
miesto a každé tarifné pásmo, pod `magna:<EIC kód>`. Recorder si k nim vedie kumulatívny
súčet, takže história zostáva aj po reštarte a dá sa použiť v Energy dashboarde.

### Zostatok požičovne

Portál saldo **nezverejňuje** — vie sa z neho vyčítať len mesačný tok dnu
(prebytok výroby) a von (vrátené z požičovne). Absolútnu hladinu preto zadáš
raz z faktúry (položka nespotrebovanej požičanej elektriny) v *Konfigurovať*
a odvtedy sa dopočítava:

```
zostatok = ukotvenie z faktúry + Σ (prebytok − vrátené) za mesiace po ukotvení
```

Nedrží sa pritom žiadny stav — pri každom obnovení sa celý rad prepočíta
z toho, čo povie portál. Do súčtu vstupujú **len mesiace, kde majú dáta oba
toky**: bežiaci mesiac má prebytok a nulové výbery (tie pribudnú až pri
fakturácii), takže by zostatok umelo nafúkol. Koľko mesiacov sa započítalo
a po ktorý, je v atribútoch senzora.

Bez zadaného ukotvenia senzor nevznikne — mesačné toky fungujú aj tak.

#### Prečo je to odhad a nie presné číslo

**Banká sa len prebytok dodaný pri kladných spotových cenách.** Faktúra to má
ako samostatnú položku („Požičané množstvo (pri kladných spotových cenách)"),
ale **portál ju nezverejňuje** — pozná len dodaný prebytok. Overené na faktúre
za 08/2026 do centa:

```
1 516,76 + 1 229,10 (požičané) − 601,00 = 2 144,87  ← faktúra
1 516,76 + 1 297,54 (prebytok) − 601,00 = 2 213,30  ← čo vie integrácia
```

Rozdiel 68,43 kWh je prebytok dodaný v hodinách so záporným spotom, teda
**5,3 % mesačného prebytku**. Odhad preto rastie rýchlejšie než skutočnosť.

Preto: **po každej faktúre prepíš ukotvenie** novým číslom z položky
*Zostatok do nasledujúceho obdobia*. Medzi faktúrami je hodnota orientačná.

#### Priebežný odhad

Druhý senzor, **Zostatok požičovne (priebežný odhad)**, pripočíta aj mesiace,
ktoré ešte nie sú vyfakturované:

```
priebežný = zostatok + Σ (prebytok − spotreba) za nevyfakturované mesiace
```

Kým je v banke kredit, vráti sa z nej celá spotreba (faktúra 08/2026:
spotreba 601,00 = vrátené 601,00), takže spotreba je dobrá náhrada za výbery,
ktoré portál ešte nepozná. Bez toho by zostatok celý mesiac stál a na začiatku
mesiaca by na desať dní vypadol aj predošlý mesiac, kým nepríde faktúra —
v zime je to skok o stovky kWh.

**Môže vyjsť záporne.** Banka taká byť nemôže, ale záporné číslo je
užitočné: je to odhad, koľko elektriny sa už muselo dokúpiť za pásmové ceny.
Ktoré mesiace sú nevyfakturované, je v atribúte `nevyfakturovane_mesiace`.

> Pôvodne to mal byť template senzor nad štatistikami. Nejde to: **šablóny
> v Home Assistante sa na long-term statistics nevedia pozrieť.** Šlo by to
> len cez SQL senzor nad tabuľkou `statistics`, čo je krehké.

## Čo integrácia nedá

- **Živý zostatok neexistuje.** Portál sám hlási, že *priebehy vrátenej
  elektriny pre požičovňu sa generujú pri vystavovaní faktúry, spravidla
  v prvej dekáde nasledujúceho mesiaca.* Údaje o výberoch z banky teda
  zaostávajú aj o päť týždňov. Toto je na strane dodávateľa a nedá sa obísť;
  priebežný odhad ich nahrádza spotrebou.
- **Spotreba a výroba chodia D+1.** Portál zobrazuje „aktuálne údaje za
  včerajší deň“.
- **Ceny a produkty sa nečítajú.** Sú v HTML kartách portálu, nie v dátovom
  API.
- **Nič to nepredpovedá.** Je to účtovníctvo minulosti, nie riadiaci vstup.

## Inštalácia

Najrýchlejšie tlačidlom **Otvor v HACS** hore — otvorí HACS s predvyplneným
repozitárom. Ručne: HACS → Integrations → ⋮ → Custom repositories →
`https://github.com/proocho/ha-magna`, kategória *Integration*. Potom Nastavenia → Zariadenia a služby → Pridať
integráciu → **Magna iPortál**.

Prihlasovacie údaje sú rovnaké ako do zákazníckeho portálu Magna. Zadávajú sa
v HA a ukladajú sa do config entry – nikde inde.

## Ako to funguje

Portál nemá dokumentované API. Integrácia používa to isté rozhranie ako jeho
vlastný web:

```
GET  /                    -> PHPSESSID
POST /ajax/login.php      login, heslo
POST /ajax/load.php       chartType, date, interval, option, typ,
                          eic, poradie[], force, granularity
POST /ajax/logout.php
```

Tri veci, ktoré stoja za zmienku, lebo sa na nich dá pošmyknúť:

1. **Bez hlavičiek prehliadača portál vracia HTTP 466.** Treba `User-Agent`,
   `Accept` a `Accept-Language`.
2. **Parameter `option` nie je token**, hoci vyzerá ako dlhý hash – je to
   viditeľný text vybraného odberného miesta. Portál to robí rovnako
   (`mg_get_data()` v `js/scripts.min.js`).
3. **Poradie sérií v odpovedi nezodpovedá poradiu riadkov v súhrne.** Overené
   v demo režime, kde prvá séria patrila druhému riadku tabuľky. Integrácia
   preto páruje podľa `series_names`, a keď ho portál nepošle, podľa toho,
   ktorému súčtu sa séria zhoduje.
4. **`eic` nie je identita, len poradie v rozbaľovačke.** Keď zákazníkovi
   pribudne odberné miesto, indexy sa posunú. Identita sa preto stavia na EIC
   kóde zo začiatku labelu.
5. **`typ` je tarifný pohľad, nie druh miesta.** `radio_standard` má hodnotu
   `1`, `radio_4t` hodnotu `0`.

Súčty sa **neskladajú zo sérií** – portál ich posiela hotové v `text_sumar`,
takže sa zobrazuje presne to, čo vidí užívateľ v portáli.

### Rýchly štart a cache

Stiahnuté mesiace sa ukladajú na disk (`.storage/magna.<entry_id>`). Po
reštarte Home Assistant naštartuje hneď z nich a nové a chýbajúce mesiace
dotiahne na pozadí, takže pomalý portál neblokuje štart. Pri úplne prvom
spustení bez cache sa stiahnu len posledné dva mesiace a zvyšok histórie
(po ukotvenie) na pozadí; dovtedy sa nezobrazuje odhad zostatku a neimportujú
sa štatistiky, lebo by vyšli z neúplného radu.

## Upozornenie

Neoficiálna integrácia, nijako nesúvisí s MAGNA ENERGIA, a.s. Portál sa môže
kedykoľvek zmeniť a integrácia potom prestane fungovať. Sťahuje sa dvakrát
denne – mesačné dáta častejšie nemá zmysel.

## Ikona integrácie

Ikona je priamo v integrácii (`custom_components/magna/brand/`) a Home Assistant
ju od verzie 2026.3.0 servíruje sám cez `/api/brands/integration/magna/icon.png`
([brands proxy API](https://developers.home-assistant.io/blog/2026/02/24/brands-proxy-api)).
Do repozitára `home-assistant/brands` sa ikony custom integrácií už neposielajú.

Ikona je **vlastná** – batéria so slnkom, teda uložené slnko. Logo MAGNA ENERGIA
sa tu zámerne nepoužíva, aby integrácia nevyzerala ako oficiálna.

## Licencia

MIT

[hacs-badge]: https://img.shields.io/badge/HACS-Custom-41BDF5.svg
[hacs-url]: https://github.com/hacs/integration
[release-badge]: https://img.shields.io/github/v/release/proocho/ha-magna
[release-url]: https://github.com/proocho/ha-magna/releases
