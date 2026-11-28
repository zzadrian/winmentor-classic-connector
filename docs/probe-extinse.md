# Probe extinse Classic/DocImpServer

Rezultate din 02.10.2026, exclusiv TESTDEV, luna 10/2026. Classic BDE 26.071/1,
DocImpServer BDE 26.071/3, Python 3.14.7 x64 și pywin32 312. Au fost executate
38 de probe seriale COM și importul manual dedicat bonurilor de achiziție.
Finalizarea unui script de probă nu înseamnă că funcția testată a reușit:
au fost păstrate și respingerile, excepțiile și rezultatele incorecte.

Verificarea a folosit citiri COM, interfața WinMENTOR și câmpuri selectate dintr-o
copie rece a firmei fictive, după închiderea proceselor. Baza Paradox nu a fost
modificată direct. Copia rece este instrument de diagnostic, nu soluția propusă
pentru citirea datelor în produs.

## Rezultate

| Operație | Probă și rezultat | Limită |
|---|---|---|
| Bon achiziție PF, REMAT | Import manual BA 960002; 0,125 T × 50; NIR 930011; obligație 6,25; nota 3711=462 | COM direct neidentificat; repetarea și `Operatie=M` respinse ca deja preluate |
| Factură ieșire | 970001, 0,100 × 100, înlocuită cu 0,150 × 120; retrimitere fără dublare | Nu s-a probat suprascriere după încasare |
| Comandă client/furnizor | 980001/980002; 0,250 × 100 → 0,375 × 110; câte un rând și după retrimitere; stoc neschimbat | Nu s-au probat rezervarea și livrarea parțială |
| Factură la aviz intrare | `TipDocImpus=9`, legare de aviz, fără încă o recepție în stoc | Citirile uzuale omit documentul; schimbarea prețului produce diferență contabilă |
| Aviz ieșire/factură la aviz | Selectori 20/26; avizul scade 0,050 T; factura nu mai scade stocul | Schimbarea prețului pe factura la aviz produce diferență contabilă |
| Încasare | Factura și soldul se actualizează; notă 5311=4111 | Retrimiterea dublează încasarea |
| Plată | Factura și soldul se actualizează | Retrimiterea dublează plata; notele contabile lipsesc în copia verificată |
| Transfer gestiuni | 940004, TST → TST2, 0,050 T → 0,080 T; retrimitere fără dublare | Același cont 3711 la ambele gestiuni; transfer între conturi diferite neprobat |
| Notă contabilă | 995001, 6588=7588, valoare 1; confirmată în jurnal | Numai creare; fără suprascriere/retrimitere |
| TVA și rotunjire | 920007, 0,333 × 1,23, TVA 21%, bază 0,41 + TVA 0,09 = 0,50 | Un singur caz, nu toate regimurile TVA |
| Aviz în valută | `Moneda=EUR`, curs 5; înlocuire preț 12 și curs 5,1; 1,20 EUR, notă 6,12 lei | `Moneda=Euro` este acceptată, dar devine lei/curs 1 fără eroare |
| Retur marfă | 970004, cantitate −0,010 × 120; stoc +0,010; sold −1,20; retrimitere stabilă | Legarea de factura inițială și compensarea nu sunt probate |
| Factură neoperată | 970005, `Operat=N`; apare în documente, fără stoc/sold/notă | `GetSoldFactNeop` continuă să ridice excepție |

Conturile și cota TVA din tabel sunt datele laboratorului, nu reguli contabile
impuse altor firme. Valorile de jurnal pentru facturile cu preț modificat sunt
tratate mai jos ca probe negative, nu ca documente validate contabil.

## Bonul de achiziție REMAT

Ruta funcțională este MENTOR → Interne → Import date din alte aplicații →
Intrări de la persoane fizice. Dialogul este „BONURI ACHIZITIE”; în laborator a
fost ales carnetul „Nota intrare receptie”, seria goală.

```ini
[InfoPachet]
AnLucru=2026
LunaLucru=10
TipDocument=BON ACHIZITIE
TotalBonuri=1
[Bon_1]
Operatie=A
NrDoc=960002
Data=02.10.2026
CodFurnizor=2
TipAchizitie=0
NrNir=930011
DataNir=02.10.2026
TotalArticole=1
Observatii=TEST FICTIV BON REMAT
[Items_1]
Item_1=TST-MAT4;T;0.125;50;TST;;;;
```

Tipul intern este 4, prefix BA. `GetReceptii` citește NIR-ul, iar
`GetSolduriFurn` întoarce obligația de 6,25 cu tip numeric 4, dar eticheta generică
„Factura”. `GetIntrari` nu include BA. Tipul numeric trebuie păstrat; denumirea
generică nu transformă bonul în factură.

Retrimiterea identică și fișierul modificat cu `Operatie=M`, 0,200 × 60, au
afișat „DEJA PRELUAT”. Importul modificat nu a fost continuat ignorând erorile.
Bonul a rămas unul singur, cu cantitatea și valoarea inițiale.

`FactIntrareValida` respinge antetul `BON ACHIZITIE` cu 112. Tipoteca instalată nu
expune o funcție dedicată BA. Kitul public curent descărcat în această etapă are
același executabil DocImpServer ca cel instalat, SHA-256
`7cbba47d34842a554178d85546e39c9cad4b06cb077c0c18f11c47a310d2921b`.
Nu s-a făcut upgrade. Nu declarăm că importul COM BA este imposibil în toate
versiunile; în versiunea verificată nu avem o rută demonstrată. Produsul trebuie
să raporteze această capabilitate ca indisponibilă. Automatizarea meniului rămâne
o probă de laborator, nu un serviciu de producție validat.

`TipAchizitie=0` acoperă generatorul REMAT actual. Tipurile 1/2, reținerile,
impozitele, plata BA și suprascrierea BA necesită probe distincte.

## Factura la aviz și prețul

Pentru intrări se păstrează pachetul `FACTURA INTRARE`, secțiunile `Factura_n`,
`Operatie=A`, și se adaugă `TipDocImpus=9` în InfoPachet și
`Item_1_NrAviz=910004` în Items_1. Avizul 910004 avea 0,200 T × 80. Factura
920006 cu aceleași cantitate/preț nu a mărit stocul din nou. Relația către aviz a
fost confirmată în interfață și în copia rece.

Controlul anterior, factura 920002 la avizul 910002, păstrează valoarea 25 și
nota 408=401 de 25. O factură obișnuită cu selectorul 1 și `Item_1_NrAviz` a
creat încă o intrare în stoc. Câmpul de legare singur nu selectează fluxul corect.

Pentru ieșiri, pachetul rămâne `FACTURA IESIRE`, validat prin `DateValide` și
importat prin `ImportaFacturi`. `TipDocImpus=20` creează avizul de ieșire;
`TipDocImpus=26` și `Item_1_NrAviz=970002` creează factura la acest aviz.
Avizul 970002 a scăzut 0,050 T, iar factura 970003 de 7 lei nu a mai scăzut stoc.
Retrimiterea aceleiași facturi a lăsat soldul/stocul neschimbate.

Proba intenționată de schimbare a prețului a arătat de ce răspunsul COM 1 nu
este suficient:

| Document | După schimbare, document/obligație | Nota rămasă în jurnal |
|---|---|---|
| Intrare 920006, preț 80 → 90 | 18 | 408=401, 16 |
| Ieșire 970003, preț 140 → 150 | 7,50 | 4111=418, 7 |

[Manualul Classic, Intrări](https://download.winmentor.ro/WinMentor/Documentatie/Help%20WMC/WMC%20-%20MENTOR%20-%203.Meniul%20Intrari.pdf)
precizează la „Factura la aviz” că prețurile avizului nu se modifică pe factura
ulterioară. Conectorul trebuie să verifice această condiție înainte de import.
Aplicăm aceeași restricție și ieșirilor, susținută de proba negativă de mai sus.
Nu reparăm diferențele scriind în Paradox și nu generăm automat o notă compensatoare.
Un flux separat de ajustare are nevoie de documentare și probă contabilă proprie.

`GetIntrari`, `GetSolduriFurn` și `ExistaFacturaIntrare` omit factura de intrare
tip 9. Pentru ieșire, `GetInfoIesiri(2, 0)` și `GetSolduri(0)` includ factura tip
26, dar `GetVanzariExt` o omite în probe, inclusiv cu `SetInclusivFactAviz(1)`.
Nu avem încă reconciliere exclusiv COM completă pentru facturile la avize de intrare.

## Încasări și plăți

Formatul Ext probat are o secțiune suplimentară pentru liniile stinse, diferită
de exemplele de import manual. Exemplu de încasare:

```ini
[InfoPachet]
AnLucru=2026
LunaLucru=10
TipDocument=INCASARE
Logon=UTILIZATOR_CONFIGURAT
TotalDocumente=1
[Document1]
Sursa=CASA
NumeCasa=Casa lei
ZiuaIncasarii=2
TotalIncasari=1
[Document1-Incasare1]
TipOperatie=INCASARE CLIENT
DocIncasare=C
NrDocument=990002
SimbolCarnet=
DataIncasare=02.10.2026
CodClient=1
NumarLinii=1
[Document1-Incasare1-Linia1]
Reprezinta=INCASARE FACTURA
Valoare=3
NrFactura=970001
TipFactura=INTERNA
SerieFactura=
```

Metodele sunt `IncasariValideExt` și `ImportaIncasariExt`. `DocIncasare` este
tipul documentului; numărul se trimite separat în `NrDocument`. Prima probă cu
numărul pus în `DocIncasare` a trecut de validator și a creat un document cu
numărul 0 și tip trunchiat. Validarea proprie trebuie să respingă această formă.

Plata a folosit `TipDocument=PLATA`, `ZiuaPlatii`, `TotalPlati`, secțiunile
`Document1-Plata1` și `Document1-Plata1-Linia1`, `TipOperatie=PLATA FURNIZOR`,
`DocPlata=DP`, `NrDocument=990003`, `DataPlata`, `CodFurnizor`,
`Reprezinta=PLATA FACTURA`, `Valoare=2`, `NrFactura=920005`.
Metode: `PlatiValideExt`, `ImportaPlatiExt`. Celelalte câmpuri păstrează rolul
din exemplul încasării.

Retrimiterea încasării C 990002 de 3 lei a creat o a doua încasare cu același
număr. Retrimiterea plății DP 990003 de 2 lei a creat o a doua plată cu același
număr. Citirile pe factură/lună și copia rece confirmă câte două înregistrări.
Nu sunt operații idempotente și nu se reiau automat după timeout.

Pentru plăți, legătura cu factura 920005 este corectă, iar soldul a trecut de la
8,75 la 6,75 și apoi 4,75. Totuși, jurnalul nu conține note pentru niciuna dintre
cele două plăți. Încasările au note 5311=4111. Cauza absenței notelor plăților
nu a fost stabilită: rămân de diferențiat formatul COM, configurarea și defectul
furnizorului. Această probă nu validează scrierea plăților pentru producție.

Cheia de idempotentă a conectorului trebuie salvată înainte de apel, legată de
firmă, integrare și conținut. Rezultatul necunoscut se reconciliază, nu se
retransmite. `CheckDocument('TREZ', 'C', 990002)` și varianta DP au returnat 1,
dar nu oferă numărul duplicatelor sau o cheie de business completă.

## Alte formate probate

- Comenzile folosesc `TipDocument=COMANDA` sau `COMANDA FURNIZOR`, `TotalComenzi`,
  secțiunea `Comanda_1`, `CodClient` sau `CodFurnizor`, `Operatie=A` și
  `Item_1=TST-MAT4;T;0.250;100;0;15.10.2026;TEST FICTIV;`.
  Metode: `ComenziValide`/`ImportaComenzi`, respectiv
  `ComenziFurnValide`/`ImportaComenziFurn`. Retrimiterea valorii înlocuite
  0,375 × 110 a lăsat câte o comandă în citiri.
- Transferul folosește `TipDocument=TRANSFER`, `TotalTransferuri`, `Transfer_1`,
  `GestDest=TST2`, `Operat=D`, linia `TST-MAT4;T;0.050;50;TST;` și câmpurile
  `Item_1_TipContabil=MDEP`, `Item_1_TipContabilNIR=MDEP`. Metode:
  `TransferuriValide`/`ImportaTransferuri`. Gestiunea TST2 a fost creată prin COM
  și caracterizarea ei contabilă implicită a fost completată prin WinMENTOR.
  Totalul cantității între gestiuni s-a păstrat.
- Nota folosește `TipDocument=NOTA CONTABILA`, `TotalNote`, `Nota_1`,
  `NrDoc=995001`, `Data=02.10.2026`, `Moneda=Lei`, `Gestiune=TST`, `TotalLinii=1`
  și `Item_1=X;6588;X;7588;1;TST;TEST FICTIV NC`. Metode:
  `NCValide`/`ImportaNoteContabile`. Jurnalul notei generale folosește tipul 35
  și nu reutilizează CodDoc-ul antetului NC; verificarea s-a făcut și după
  document/conturi/valoare, nu doar după un identificator numeric.
- Returul a folosit formatul facturii de ieșire, `Operat=D`, `Stornare=D`,
  `ClasificareSAFT=381` și cantitate negativă. Nota comercială este −1,20,
  iar descărcarea de gestiune este inversată cu −0,50, la costul de 50.
- Proba TVA a folosit un articol configurat cu 21% și `Item_1_TVA=0.09`.
  Jurnalul are 3711=401 de 0,41 și 4426=401 de 0,09. Nu extrapolăm la taxare
  inversă, TVA la încasare, scutiri, mai multe cote sau documente mari.

## Valută, citiri și filtre

Moneda Euro, simbol EUR, a fost introdusă în nomenclatorul firmei fictive.
`GetMonede` întoarce denumirea și simbolul. Importul trebuie să folosească
simbolul configurat. Avizul 910005 cu `Moneda=Euro`, `Curs=5` a fost acceptat,
dar a devenit lei/curs 1. Avizul 910006 cu `Moneda=EUR` a păstrat valuta/cursul.
După înlocuirea prețului și cursului, recepția arată preț 12 în valută și 61,20
în lei; 0,100 T înseamnă 1,20 EUR, respectiv 6,12 lei în jurnal.

Conectorul trebuie să rezolve moneda prin nomenclator, să respingă simbolurile
necunoscute și să recitească moneda, cursul și valoarea. Acceptarea validatorului
nu garantează că valuta s-a păstrat. Factura și decontarea în valută nu sunt
acoperite de această probă de aviz.

`GetSoldDetaliat('1', 0)` a returnat factura clientului după prima vânzare.
Lista goală anterioară reflecta absența creanțelor. Metoda mai adaugă texte de
diagnostic în `GetListaErori`; acestea nu trebuie transformate automat în succes
sau eșec fără clasificare.

`GetSoldFactNeop` ridică `Type mismatch in expression`, inclusiv cu factura
neoperată 970005 prezentă. `SetFiltruDocNeoperate(1)` a selectat **numai** factura
neoperată în `GetVanzariExt`; 0 a selectat documentele operate. Nu este un filtru
„include și neoperate”. A fost resetat la 0 după probă.

`CheckDocument` a găsit factura obișnuită cu `FACT/F`, comenzile cu `CMD/''` și
trezoreria cu `TREZ/C` sau `TREZ/DP`. Nu a găsit factura la aviz tip 26 cu FACT/F
sau BA cu INTRARI/BA. Zero nu înseamnă inexistență pentru orice document.

Citirile de comenzi, vânzări, recepții, transferuri, încasări și plăți au acum
rezultate populate. Unele câmpuri de termen din `GetDeliveryOrders` și
`GetSuppliersOrders` rămân 30.12.1899 în probe; parsarea nu le tratează ca termen
comercial valid. Nu s-a demonstrat o metodă universală de citire a firmei.

Alegerea unei firme inexistente a returnat eroare, iar citirea imediat următoare
a eșuat pe aceeași firmă inexistentă. Contextul TESTDEV/10.2026 a fost restaurat.
Aceasta nu dovedește izolarea între două firme existente sau între doi clienți.

## Condiții rămase pentru produs

Ruta COM BA, notele plăților și citirea completă a facturii la aviz de intrare
sunt lipsuri concrete de compatibilitate. Funcțiile respective trebuie ținute
dezactivate în configurația de producție până la o dovadă completă.

Mai trebuie probate identitatea documentelor cu serii/furnizori diferiți,
facturarea parțială sau cumulată a avizelor, documentele plătite/blocate,
tranziția de lună, TVA complex, comisioanele/avansurile/banca, notele cu partener,
multi-firmă, volumele mari și întreruperile în timpul scrierii. Metodele disponibile
pentru ambalaje, prețuri, subunități, oferte și inventare nu sunt declarate
compatibile doar pentru că apar în tipotecă.

Au reapărut erori native 216/217 la închiderea programelor furnizorului. Nu este
demonstrată funcționarea nesupravegheată. Nu s-a instalat un serviciu de producție
și nu s-au activat scrieri în firme reale.

## Surse și dovezi

- [Manualul oficial DocImpServer Classic, rev. 1.5](https://download.winmentor.ro/WinMentor/Documentatie/24_DocImpServer/Functii%20pentru%20interfatarea%20cu%20WinMENTOR.pdf)
- [Structuri oficiale de import manual](https://download.winmentor.ro/WinMentor/Documentatie/22_Structuri%20import%20din%20alte%20aplicatii/)
- [Manual Classic, Ieșiri](https://download.winmentor.ro/WinMentor/Documentatie/Help%20WMC/WMC%20-%20MENTOR%20-%205.Meniul%20Iesiri.pdf)
- [Manual Classic, Trezorerie](https://download.winmentor.ro/WinMentor/Documentatie/Help%20WMC/WMC%20-%20MENTOR%20-%208.Meniul%20Trezorerie.pdf)
- [Kitul public verificat](https://download.winmentor.ro/WinMentor/Versiunea_Curenta/WinMENTOR_KIT/Tools_si_alte_EXE_de_module/DocImpServer.exe.zip)

Dovezile de laborator au fost colectate pe o firmă fictivă `TESTDEV`,
`audit/winmentor-dev-2026-10-02/evidence/stage2-*.json*`: răspunsuri COM,
rezultate selectate ale reconcilierii și starea curățării laboratorului.
Fișierele de baze de date, executabilele, parolele și capturile sesiunii nu sunt
în repository. Formatele COM observate și documentația importului manual trebuie
păstrate distincte.
