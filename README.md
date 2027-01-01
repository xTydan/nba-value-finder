# NBAEDGE

Prywatny model prognoz NBA: zwycięzca, handicap, suma punktów i statystyki zawodników, porównane z cenami na Polymarket. Działa na tej samej zasadzie co CS2EDGE.

Strona: https://xtydan.github.io/nba-value-finder/

## Jak liczy

1. **Wspólny rating zawodników.** Wszystkie posiadania od 2016 r. (kto był na parkiecie i ile punktów padło) są dopasowane naraz. Nowsze ważą więcej (połowa wagi po roku), a zawodnik z małą liczbą akcji jest ściągany do oceny wynikającej z jego statystyk.
2. **Skład na dziś.** Oficjalny raport NBA o kontuzjach i lista ESPN dają szansę na grę każdego zawodnika. Niepewni są liczeni w obu wariantach, do 16 składów na drużynę. Dopóki raportu nie ma, szansa powrotu zależy od liczby opuszczonych meczów (po jednym 48%, po pięciu ok. 12%). Minuty nieobecnych przechodzą na resztę.
3. **Mecz.** Siła składów, dopasowanie drużyn, parkiet, zmęczenie i tempo dają przewagę i sumę punktów. Rozkład przewagi jest zmierzony na dawnych meczach, bo mecz nie może skończyć się remisem i zwykła krzywa myli się przy małych handicapach.
4. **Propsy.** Minuty × tempo × statystyki poprawione o siłę rywali × to, na co pozwala dzisiejszy przeciwnik, a potem poprawka z uczenia maszynowego. Wynikiem jest szansa każdej liczby punktów, zbiórek, asyst itd., więc model odpowiada na dowolną linię.
5. **Uczciwa szansa.** Model połączony z rynkiem: 40% wagi modelu przy zwycięzcy i handicapie, 35% przy sumie punktów i propsach. Rynkiem są linie DraftKings bez marży (publikuje je ESPN), a przy meczach po połowie z ceną Polymarket. Gdy linia DraftKings jest inna niż na Polymarket, model przelicza ją na tę drugą. Sama cena propsa z Polymarket niewiele mówi: na 1 138 liniach z 28–30.12.2026 „powyżej” kosztowało średnio 52 centy, a wchodziło w 45%.
6. **Typ.** Uczciwa szansa jest o co najmniej 2 punkty procentowe wyższa niż pełny koszt (cena i opłata Polymarket), średni zysk wynosi co najmniej 5%, według samych linii DraftKings cena też się opłaca, a kurs nie przekracza 4.00. Bez linii DraftKings typu nie ma. Obie drużyny muszą też złożyć raport o kontuzjach: zwykle wieczorem dzień przed meczem, a przy drugim meczu z rzędu dopiero w dniu gry. Zanim to zrobią, szansa na grę zależy od tego, jak często zawodnik odpuszczał takie mecze (Embiid i LeBron 4 na 4 w tym sezonie).
   Na propsach zwykle da się kupić tylko „powyżej” (po drugiej stronie stoi sztuczna oferta za 1–9 centów), więc typ może być tylko na „powyżej”.
7. **Stawka.** Jedna czwarta Kelly'ego, najwyżej 3 jednostki na typ i ok. 20 na całą noc. Do 100 rozliczonych typów najwyżej 1 jednostka. Jednostka to 1% budżetu.
8. **Rozliczenie.** Zawodnik, który nie zagrał, to zwrot, jak u większości bukmacherów. Polymarket rozlicza wtedy obie strony po ostatniej uczciwej cenie, czyli prawie jak zwrot. Dlatego szanse na propsach dotyczą meczu, w którym zawodnik zagra.

## Czy działa

Każdy sezon prognozowany jest tylko z wcześniejszych sezonów (9 376 meczów od 2019 r.).

| Zwycięzca meczu | Trafność od 2019 | Log loss | Trafność od 2024 | Log loss |
|---|---|---|---|---|
| Model | 67,1% | 0,6033 | 68,7% | 0,5878 |
| Elo (prosty ranking) | 64,7% | 0,6298 | 66,3% | 0,6162 |
| Kurs zamknięcia bukmacherów | 67,6% | 0,6014 | 68,3% | 0,5857 |
| Model + rynek | 67,6% | 0,6001 | 68,6% | 0,5847 |

Log loss: mniej znaczy lepiej. Średni błąd przewagi: model 10,60 pkt, kurs zamknięcia 10,51 pkt.

| Statystyka | Błąd modelu | Błąd średniej z 10 meczów | Szanse różnią się od rzeczywistości o |
|---|---|---|---|
| Punkty | 6,04 | 6,45 | 0,5 pkt proc. |
| Zbiórki | 2,51 | 2,67 | 0,4 pkt proc. |
| Asysty | 1,82 | 1,93 | 0,5 pkt proc. |
| Trójki | 1,26 | 1,32 | 0,4 pkt proc. |
| Przechwyty | 0,94 | 0,98 | 0,3 pkt proc. |
| Bloki | 0,75 | 0,78 | 0,6 pkt proc. |
| Punkty + zbiórki + asysty | 7,65 | 8,31 | 0,4 pkt proc. |

Na 2 211 liniach bukmacherów zapisanych przez poprzednią wersję (24.11–26.12.2026) model, który nie widział tego sezonu, miał log loss 0,6910, bukmacher 0,6900, a oba razem 0,6859. To jeden miesiąc i linie wybrane wcześniej przez filtr trendów, więc przewaga nie jest jeszcze pewna.

Prawdziwy sprawdzian to zakładka **Historia**: każda prognoza jest zapisana przed meczem, a typ liczy się po cenie z chwili, gdy pierwszy raz się pojawił. Porównuje płaską stawkę 1 j. z ¼ Kelly i pokazuje CLV, czyli cenę typu wobec ostatniej ceny przed startem. Ceny śledzone są do faktycznego rozpoczęcia meczu, zwykle ok. 10 minut po godzinie z terminarza.

## Skąd dane

| Co | Źródło |
|---|---|
| Posiadania, statystyki, wyniki od 2016 r. | SportsDataverse (pliki na GitHubie) |
| Terminarz, świeże wyniki, składy, kontuzje | ESPN |
| Oficjalny raport o kontuzjach | NBA (PDF co 15 minut) |
| Kursy | Polymarket |
| Linie bukmachera (szansa rynku) | DraftKings przez ESPN |

Żadne źródło nie wymaga klucza.

## Co robi się samo

- `pages.yml`: nowe dane, prognozy i publikacja strony. Od 9 godzin przed pierwszym meczem do ostatniego rozpoczęcia co 30 minut, w ostatnich 3 godzinach co 15. Poza tym kilka razy dziennie. Dwa razy dziennie zapisuje historię w `data/`.
- Discord: po każdym odświeżeniu `nbaedge/discord.py` wysyła nowe typy na prywatny kanał z linkiem do pliku Excel ze wszystkimi typami i bilansem. Plik (`nbaedge-typy.xlsx`) powstaje przy każdym odświeżeniu, leży obok strony zawsze pod tym samym adresem i otwiera się w przeglądarce. Adres webhooka kanału jest w sekrecie repozytorium `DISCORD_WEBHOOK`. Bez niego nic nie jest wysyłane.
- `timer.yml`: budzik poprzedniego. GitHub uruchamia zadania z harmonogramu tylko kilka razy na dobę, więc każde odświeżenie samo zamawia następne.
- `train.yml`: raz w miesiącu od listopada do kwietnia uczy modele od nowa. Jeśli nowe wypadają gorzej, zostają stare.
- `tests.yml`: testy po każdej zmianie kodu.

## Uruchomienie u siebie

```bash
pip install -r requirements.txt
python -m nbaedge.build --out site      # pierwsze uruchomienie pobiera ok. 110 MB
python -m http.server -d site 8000
python -m nbaedge.learn                 # uczenie od nowa, ok. 25 minut
python -m pytest
```

## Pliki

- `nbaedge/`: model i zbieranie danych. Kolejność czytania: `history`, `book`, `ratings`, `forecast`, `shapes`, `live`, `polymarket`, `bookmaker`, `market`, `journal`, `build`. Uczenie: `learn`.
- `models/`: nauczone modele i raport z testów.
- `data/journal.json`, `data/lines/`: zapis prognoz, typów i linii propsów z wynikami.
- `web/`: strona. Zasady zakładów są w `rules.js` i test pilnuje, żeby były takie same jak w `market.py`.
