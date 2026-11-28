# Compatibilitate DocImpServer Classic

Probe efectuate la 02.10.2026, exclusiv în firma fictivă TESTDEV, octombrie 2026.
WinMENTOR Classic BDE 26.071/1, DocImpServer BDE 26.071/3. Cheia de dezvoltare
este recunoscută; alegerea firmei și a lunii reușește. Restricția lunii de lucru
a cheii trebuie verificată la fiecare instalare.

[Probele extinse](probe-extinse.md) completează acest document cu bonul REMAT,
comenzi, vânzări, facturarea avizelor, trezorerie, transfer, note, TVA și valută.
Rezultatele de mai jos nu autorizează activarea scrierilor în producție.

## Avize de intrare de la furnizori

Problema era formatul pachetului. Validatorul COM respinge antetul manual
`TipDocument=AVIZ INTRARE` cu eroarea 112. Formatul acceptat folosește antetul
facturilor și selectorul `TipDocImpus=3`. Acest selector nu apare în manualul
public DocImpServer consultat. Comportamentul de mai jos a fost probat pe
versiunea instalată.

```ini
[InfoPachet]
AnLucru=2026
LunaLucru=10
TipDocument=FACTURA INTRARE
TipDocImpus=3
TotalFacturi=1
Logon=UTILIZATOR_CONFIGURAT
[Factura_1]
Operatie=A
NrDoc=910001
Data=02.10.2026
NrNir=930002
DataNir=02.10.2026
CodFurnizor=1
Operat=D
TotalArticole=1
Observatii=TEST FICTIV
[Items_1]
Item_1=TST-MAT3;T;1.250;100;TST;;;;;;
Item_1_TipContabil=MDEP
```

`Logon` este numele operatorului configurat, nu parola. Nomenclatoarele trebuie
să existe deja. MDEP și TST sunt configurația laboratorului; nu se impun altor
firme. Numărul/data NIR-ului sunt necesare în această probă COM.

Ordinea apelurilor este autentificare, selectare firmă, selectare lună, configurare
identificatori, `SetDocsData` cu vectorul liniilor, `FactIntrareValida`, verificarea
erorilor, `ImportaFactIntrare`, verificarea erorilor și recitire. `GetDocFromFile`
funcționează de asemenea, dar `SetDocsData` permite transferul în memorie.

Rezultatul inițial a fost un document cu tip intern 2 și prefix AE, o recepție de
1,25 T la 100, stoc de 1,25 T și niciun sold de factură la furnizor. Tipul a fost
verificat și într-o copie numai pentru citire a tabelei de diagnostic. Conectorul
nu trebuie să scrie direct în tabelele Paradox.

`TipDocImpus=6` este alt flux: validatorul cere subunitatea furnizoare. Nu se
folosește pentru avizul primit de la un furnizor obișnuit.

## Suprascriere

Se retransmite documentul complet cu `Operatie=A`. `Operatie=M` este respinsă cu
eroarea 202. Nu implementăm o modificare parțială prin omiterea câmpurilor.

| Probă | Rezultat verificat |
|---|---|
| Aviz 1,25 T × 100 → 2,5 T × 120 | Un singur document, stoc 2,5 T, fără sold de factură |
| Retrimitere 2,5 T × 120 | Tot un document și 2,5 T în stoc |
| Înlocuire cu două articole | 1,2 T MAT3 și 3,4 T MAT4 |
| Retrimitere fără linia MAT4 | Linia dispare din document; stoc MAT4 zero |
| Factură 1,5 T × 200 → 2 T × 250 | Soldul facturii trece de la 300 la 500, fără dublare |
| Diminuare 0,5 T din stocul MAT3 | Stocul scade cu exact 0,5 T |
| Aviz modificat după diminuare: 2,5 → 3 T | Import acceptat; stocul total crește cu 0,5 T, diminuarea rămâne reflectată |

Ultima probă arată că simpla existență a unei mișcări ulterioare nu garantează că
WinMENTOR va refuza suprascrierea. Conectorul trebuie să aplice propriile condiții
de autorizare și verificare. Suprascrierea unui aviz deja facturat, a unei facturi
deja plătite ori a documentelor mutate în altă lună sau blocate contabil încă
necesită probe distincte. Suprascrierea cu preț schimbat a facturii la aviz a fost
probată separat și a produs diferențe contabile; trebuie blocată.

Identitatea documentului nu trebuie redusă la număr. Firma, luna, tipul,
furnizorul, seria și numărul trebuie păstrate. Schimbarea furnizorului/seriei sau
a lunii nu se tratează automat ca suprascriere. Sunt necesare probe suplimentare
pentru toate coliziunile. O reluare după pierderea răspunsului cere reconciliere,
chiar dacă retrimiterea identică a reușit în laborator.

Stocul poate include poziții vechi cu cantitate zero după suprascriere. Numărul
pozițiilor nu reprezintă numărul documentelor; reconcilierea însumează cantitățile
pe articol și gestiune și verifică documentul și recepția separat.

## Nomenclatoare și configurare

Au reușit `AdaugaPartener`, `ModificaPartener`, `AdaugaGestiune` și `AddProduct`.
Firma nouă avea tipuri contabile standard fără simboluri. Simbolul MDEP a fost
completat prin interfața WinMENTOR pentru tipul „Marfa in depozit”. Fără această
configurare, validarea semnala lipsa contului de recepție sau un tip contabil
inexistent. Fișierele auxiliare Articole.txt/Gestiuni.txt nu au creat automat
nomenclatoarele în probele COM.

Pozițiile AddProduct probate, numerotate de la zero: 0 identificator articol,
1 denumire, 2 identificator producător, 3 tip articol, cu 0 pentru bun și 1 pentru
serviciu în laborator, 4 UM, 5 tip serie, 6 procent TVA, 12 simbol tip contabil,
13 simbol gestiune. Payloadul cu 21 de poziții a creat MAT3/MAT4 ca bunuri cu UM T,
TVA 0 și gestiune TST. Schema integrală rămâne de verificat.

Nu reutilizăm ordinea câmpurilor WMGenCmd/Enterprise pentru Classic. O probă cu
ordinea greșită a creat un articol fără UM și una a creat un serviciu; acestea
au rămas numai în firma fictivă și nu au fost folosite la importurile financiare.

## Execuție și citire

Probele PowerShell x86 au rulat serial în sesiunea interactivă Windows. Python
3.14.7 x64 cu pywin32 312 și `win32com.client.Dispatch` a citit direct intrările,
stocurile și soldurile. Pentru metodele cu parametru `out Error`, apelul dinamic
`GetIntrari(0)` returnează perechea `(rows, error)`. Se verifică valoarea returnată,
nu o variabilă locală care a rămas zero. `DumbDispatch` nu a funcționat în probă.

Python a și importat avizul 910002, prin `SetDocsData`, din sesiunea Windows 0,
în timp ce utilizatorul era conectat pe desktop. Douăzeci de runde cu câte trei
citiri au durat 78–95 ms pe rundă. Procesul Python ocupa aproximativ 25 MB RAM;
aceasta nu include memoria DocImpServer. Datele sunt puține și fictive. Python
rămâne alegerea pentru adaptor; probele nu justifică o rescriere în Rust sau Go.

Nu există încă dovadă suficientă pentru funcționare ca serviciu fără desktop,
izolare între două firme, recuperare după întreruperea unei scrieri sau timp
garantat pentru baze mari. Importurile de laborator cu una/două linii au durat
aproximativ 0,21–0,40 s, fără timpul de pornire COM; nu sunt un test de capacitate.

## Rezultate suplimentare și limite

- Mărirea de stoc utilizează `ReglareInventarValida(1)` și
  `ImportaReglareInventar(1)`. În configurația de laborator s-au completat prin
  WinMENTOR contul pentru mărire la MDEP și caracterizarea implicită a gestiunii
  TST. O mărire nouă după configurare a reușit fără dialog, 0,25 T × 50.
- Mărirea 940002 a fost înlocuită de la 0,5 la 0,75 T și retrimisă fără dublare.
  Diminuarea 940001 a fost înlocuită de la 0,5 la 0,75 T. Verificarea unei copii
  numai pentru citire a TRANSF.DB confirmă câte un document operat, tip 15 și 14.
  Prima mărire fără configurare și prima înlocuire a acesteia au afișat un dialog
  de eroare, deși importul a returnat 1 și a schimbat stocul. Această contradicție
  nu permite validarea exclusiv după stoc. Copia rece finală conține notele
  607=3711 de 90 pentru diminuarea 940001, respectiv 3711=607 de 37,5 și 12,5
  pentru măririle 940002/940003. Acestea sunt valorile finale după configurare;
  nu demonstrează coerența imediată a primei încercări cu dialog de eroare.
- Bonul de consum 950001, importat prin `BonuriConsumValide` și
  `ImportaBonuriConsum`, a scăzut 0,1 T. Înlocuirea cu 0,2 T a scăzut diferența,
  iar retrimiterea nu a scăzut încă o dată. `GetInfoBonConsum(950001, '', 0)`
  returnează cantitatea 0,2 și prețul 50. Prefixul afișat BC nu este seria goală
  a acestui bon. Rândurile conțin și caractere CR între câmpuri.
- Factura BF Actual cu 1,234 T × 123,45, preț de înregistrare explicit 123,45,
  a produs recepția corespunzătoare și sold 152,34. Celelalte câmpuri opționale
  din cele 11 sunt goale în exportatorul actual; nu pretindem că au fost testate
  cu valori doar fiindcă există pozițiile în format.
- `ModificaArticol('TST-MOD;TST-MOD-INT;TEST ARTICOL NUME MODIFICAT')` a schimbat
  codul folosit de citiri și denumirea, dar a returnat **0 fără erori**. Reconcilierea
  a confirmat schimbarea și vechiul identificator nu a mai fost găsit.
- `ModiProduct` a acceptat cele opt câmpuri
  `TST-MOD-INT;1;;121.50;N;TEST DESCRIERE MODIFICATA;TEST ARTICOL MODIPRODUCT;`.
  Denumirea și prețul 121,5 au fost recitite. Efectul câmpului de descriere și
  schimbarea identificatorului prin ultimul câmp nu au fost demonstrate.
- Partenerul PF de probă a fost creat cu adresă/localitate/județ/țară și cod fiscal
  intenționat fictiv, format din 13 zerouri. Citirea confirmă PF. Acceptarea de către
  COM nu este o validare a CNP-ului; nu s-a efectuat nicio verificare ANAF.
- `GetProducts('02.10.2026 16:00:00', 0)` a întors lista goală după modificarea
  articolului. Nu bazăm sincronizarea exclusiv pe data ultimei modificări.
- `GetInfoPart('1', 0)` funcționează. `GetSoldDetaliat('1', 0)` a returnat factura
  după introducerea unei vânzări către client; lista inițial goală nu demonstra
  o defecțiune. Rămâne text de diagnostic în `GetListaErori`.
  `GetSoldFactNeop('1', 0)` ridică `Type mismatch in expression`, inclusiv după
  crearea unei facturi neoperate. `GetSoldPart` nu este echivalent cu lista facturilor neachitate:
  în probă a inclus și alte valori ale partenerului. Domeniul contabil al fiecărei
  citiri trebuie păstrat explicit.
- `CheckDocument` a identificat factura de ieșire obișnuită, comenzile și
  încasarea/plata cu tipurile FACT/CMD/TREZ. Nu a găsit factura la aviz, avizul
  sau BA cu variantele încercate. Nu este o verificare universală a inexistenței.
  Nici `ExistaFacturaIntrare` nu găsește avizele de intrare sau factura tip 9.
- Selectorul 9 este confirmat ca factură la aviz de intrare, cu
  `Item_1_NrAviz`. Legarea corectă nu crește încă o dată stocul; proba la preț
  neschimbat are nota 408=401. Citirile `GetIntrari`/`GetSolduriFurn` o omit.
  Schimbarea prețului a modificat documentul/obligația, dar nu nota contabilă.
  Manualul Classic precizează că prețul avizului nu se schimbă pe factura
  ulterioară. Selectorul 1 cu `Item_1_NrAviz` produce încă o intrare în stoc și
  nu se folosește pentru această operație. Vezi [proba detaliată](probe-extinse.md).
- Pachetul manual `BON ACHIZITIE` este respins cu 112 de `FactIntrareValida`.
  Tipoteca instalată nu expune o metodă dedicată bonurilor de achiziție. Ruta
  directă pentru REMAT rămâne nedemonstrată; bonul fiscal nu este un substitut.
  Importul manual dedicat a creat BA 960002, 0,125 T × 50, cu stoc, NIR și
  obligație de 6,25 către PF, nota 3711=462. Retrimiterea identică și încercarea
  cu `Operatie=M` au fost respinse ca deja preluate. Nu avem suprascriere BA.
- Au apărut erorile native 216/217 la închiderea unor procese WinMENTOR sau
  DocImpServer. Nu s-a demonstrat o oprire curată repetabilă după toate scrierile.
  Un serviciu trebuie să serializeze COM, să observe blocajele și să păstreze
  scrierile cu rezultat necunoscut, fără restart/reimport automat.

Aceste rezultate sunt probe de compatibilitate. Izolarea între două firme,
transportul criptat, jurnalul durabil, instalatorul, scenariile de întrerupere și
review-urile produsului nu sunt încă livrate. Nu există conector de producție
activ și nu s-a modificat aplicația web.

## Surse oficiale

- [Funcții pentru interfațarea cu WinMENTOR, rev. 1.5](https://download.winmentor.ro/WinMentor/Documentatie/24_DocImpServer/Functii%20pentru%20interfatarea%20cu%20WinMENTOR.pdf)
- [Import manual avize de intrare](https://download.winmentor.ro/WinMentor/Documentatie/22_Structuri%20import%20din%20alte%20aplicatii/Intrari%20pe%20aviz%20.pdf)
- [Import facturi de intrare](https://download.winmentor.ro/WinMentor/Documentatie/22_Structuri%20import%20din%20alte%20aplicatii/Facturi%20de%20intrare.pdf)
- [Diminuări de stoc](https://download.winmentor.ro/WinMentor/Documentatie/22_Structuri%20import%20din%20alte%20aplicatii/Diminuare%20de%20stoc.pdf)
- [Măriri de stoc](https://download.winmentor.ro/WinMentor/Documentatie/22_Structuri%20import%20din%20alte%20aplicatii/Mariri%20de%20stoc.pdf)
- [Bonuri de consum](https://download.winmentor.ro/WinMentor/Documentatie/22_Structuri%20import%20din%20alte%20aplicatii/Bonuri%20de%20consum.pdf)
- [Intrări pe bon de achiziție](https://download.winmentor.ro/WinMentor/Documentatie/22_Structuri%20import%20din%20alte%20aplicatii/Intrari%20pe%20bon%20achizitie.pdf)

Documentația importului manual și comportamentul COM sunt surse diferite. Când
ele diferă, documentăm separat formatul acceptat în versiunea probată.
