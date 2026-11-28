# Alegerea runtime-ului

Pentru adaptorul local alegem Python cu pywin32. Probele au folosit Python 3.14.7
x64 și pywin32 312, inclusiv import direct COM. Într-un set mic de date, procesul
Python a ocupat aproximativ 25 MB, iar 20 de runde de câte trei citiri au folosit
aproximativ 0,016 secunde CPU în procesul Python. Costul DocImpServer este separat;
unul dintre procesele observate ocupa aproximativ 34 MB. Aceste măsurători nu sunt
un test pe baza reală și nu reprezintă limite garantate.

Rust și Go ar putea reduce costul procesului propriu, dar probele nu indică un
consum Python care să justifice schimbarea. COM, blocajele/dialogurile furnizorului
și consistența contabilă rămân aceleași indiferent de limbaj. Vom reevalua dacă
profilarea pe volume reprezentative arată că procesarea Python este problema.

Implementarea trebuie să separe procesul care comunică prin rețea de cel care
ține sesiunea COM. Acesta din urmă execută o singură operație la un moment dat,
cu firmă și lună alese explicit și verificate. O selecție eșuată oprește operația.
Până la proba izolării între instanțe, nu se paralelizează operații pentru firme
diferite pe aceeași instalare BDE.

Transportul propus este HTTPS inițiat din Windows, cu verificarea certificatului,
identități separate pe integrare/instalare și permisiuni locale pentru fiecare
firmă și operație. Cererile nu aleg căi de disc, metode COM arbitrare sau comenzi
shell. Datele și secretele locale pot fi protejate cu DPAPI în contextul contului
dedicat, împreună cu ACL-uri restrictive. Baza din 6 octombrie implementează aceste controale. Testele DPAPI necesită Windows;
DPAPI nu izolează față de administratorul calculatorului.

Jurnalul trebuie salvat înaintea unei scrieri, să lege cheia de idempotentă de
identitatea integrării/firmei și de conținutul cererii, iar succesul să depindă de
recitire. Timeout-ul sau moartea procesului nu înseamnă că importul nu s-a produs.
O asemenea operație intră în reconciliere și nu se retransmite automat.

Probele extinse au confirmat necesitatea acestui jurnal: repetarea identică a
încasărilor/plăților creează duplicate. Python a executat serial fluxurile extinse,
dar procesele furnizorului au afișat din nou erori 216/217 la închidere. Coada
locală de scripturi a laboratorului nu este interfața produsului și nu se expune
în rețea. Nu este un test de securitate, izolare multi-firmă sau capacitate.

Sursa pentru protecția locală este [documentația Microsoft DPAPI](https://learn.microsoft.com/en-us/windows/win32/api/dpapi/nf-dpapi-cryptprotectdata);
verificarea identității serverului trebuie păstrată conform
[documentației Python TLS](https://docs.python.org/3/library/ssl.html).

## Implementarea inițială

Pachetul cere Python 3.12 sau mai nou, cu pywin32 312 pe Windows. API-ul, jurnalul
și testele pot rula pe Linux în modul mock. Exportul BIFF8 folosește xlwt 1.3.0,
iar xlrd 2.0.2 verifică fișierele în teste. Dependențele rezolvate sunt în uv.lock.
Nu există migrare automată a jurnalului sau scriere directă în Paradox.
