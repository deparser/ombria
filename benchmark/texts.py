"""
Invented Italian and English texts with the sensitive values marked by hand. Every person, code and address is
fictional.

``[[TYPE|text]]`` marks a sensitive value. The rest of a text must not be masked: it measures the over-masking, and
the texts named "nothing: ..." have no sensitive value at all.
"""

# the texts used while the rules were written: the figures on them are optimistic
DEVELOPMENT_TEXTS: list[tuple[str, str]] = [
    (
        "letter",
        (
            "Gentile Dott.ssa [[PERSON|Giulia Bianchi]],\nle scrivo per conto del mio cliente, il sig. [[PERSON|Luca Ferrari]], "
            "nato a [[LOCATION|Torino]] il [[DATE|12/05/1978]] e residente in [[ADDRESS|via Giuseppe Garibaldi 45, 10122]] "
            "[[LOCATION|Torino]]. Il suo codice fiscale è [[ID|FRRLCU78E12L219W]] e la partita IVA della sua ditta, "
            "[[ORG|Ferrari Impianti S.r.l.]], è [[ID|01234567897]]. Per il rimborso può usare l'IBAN "
            "[[ID|IT60 X054 2811 1010 0000 0123 456]], intestato a [[PERSON|Ferrari Luca]] presso [[ORG|Banca Intesa]]. "
            "Mi trova a [[EMAIL|luca.ferrari@example.com]] oppure al [[PHONE|338 1234567]]. Cordiali saluti,\n"
            "[[PERSON|Paola Neri]]"
        ),
    ),
    (
        "informal chat",
        (
            "ciao, sono [[PERSON|Marco]], il mio numero è [[PHONE|347 111 2233]] e abito a [[LOCATION|Bologna]] in "
            "[[ADDRESS|via Zamboni 12]]. Mi serve una mano con la dichiarazione dei redditi, ho già mandato tutto a "
            "[[PERSON|Elena Conti]]."
        ),
    ),
    (
        "lowercase names",
        (
            "ieri [[PERSON|mario rossi]] ha chiamato lo studio per dire che [[PERSON|anna verdi]] non può venire, "
            "scrivetegli a [[EMAIL|m.rossi@example.org]]."
        ),
    ),
    (
        "form in capitals",
        (
            "COGNOME E NOME: [[PERSON|ROSSI MARIO]]\nNATO A: [[LOCATION|NAPOLI]] IL [[DATE|03/04/1990]]\n"
            "CODICE FISCALE: [[ID|RSSMRA90D03F839K]]\nRESIDENZA: [[ADDRESS|VIA TOLEDO 100, 80134]] [[LOCATION|NAPOLI]]"
        ),
    ),
    (
        "csv",
        (
            "id,nome,cognome,email,iban\n"
            "1,[[PERSON|Anna]],[[PERSON|Verdi]],[[EMAIL|anna.verdi@example.org]],[[ID|IT60X0542811101000000123456]]\n"
            "2,[[PERSON|Paolo]],[[PERSON|Neri]],[[EMAIL|p.neri@example.org]],[[ID|IT28W8000000292100645211208]]\n"
            "3,[[PERSON|Sara]],[[PERSON|Gallo]],[[EMAIL|sara.gallo@example.org]],[[ID|IT60X0542811101000000654321]]"
        ),
    ),
    (
        "codes with typos",
        (
            "Il mio codice fiscale è [[ID|RSSMRA85T10A562X]] (credo di aver sbagliato l'ultima lettera) e l'IBAN è "
            "[[ID|IT60X0542811101000000123457]]. La partita IVA dell'azienda è [[ID|01234567890]]."
        ),
    ),
    (
        "email signature",
        (
            "Cordiali saluti\n[[PERSON|Dott. Paolo Neri]]\n[[ORG|Studio Neri & Partner]]\n[[ADDRESS|via Roma 10, 20121]] "
            "[[LOCATION|Milano]]\nTel. [[PHONE|02 9876 5432]] - [[EMAIL|paolo.neri@example.com]]"
        ),
    ),
    (
        "contract",
        (
            "Tra la società [[ORG|Alfa Costruzioni S.p.A.]], con sede in [[ADDRESS|Corso Italia 5]], [[LOCATION|Torino]], "
            "P.IVA [[ID|09876543210]], rappresentata dal legale rappresentante [[PERSON|Giovanni Lombardi]], e il "
            "sig. [[PERSON|Carlo Esposito]], residente a [[LOCATION|Napoli]], si conviene quanto segue. Il pagamento "
            "avverrà sul conto [[ID|IT60X0542811101000000999888]]."
        ),
    ),
    (
        "medical",
        (
            "Il paziente [[PERSON|Carlo Esposito]], 54 anni, nato il [[DATE|15/09/1971]], viene seguito dalla dott.ssa "
            "[[PERSON|Rita Marino]] presso l'[[ORG|Ospedale San Camillo]] di [[LOCATION|Roma]]. Recapito: "
            "[[PHONE|+39 06 1234 5678]]."
        ),
    ),
    (
        "phones",
        (
            "Chiamami al [[PHONE|+39 333 1234567]], al [[PHONE|(+39) 333-7654321]], al [[PHONE|0039 347 9876543]] oppure "
            "in ufficio allo [[PHONE|011 555 0199]]."
        ),
    ),
    (
        "first or last name only",
        (
            "[[PERSON|Luca]] ha detto a [[PERSON|Ferrari]] di scrivere a [[PERSON|Ferrari Luca]] entro venerdì. "
            "Poi [[PERSON|Giulia]] ha risposto che [[PERSON|Bianchi]] era in ferie."
        ),
    ),
    (
        "english",
        (
            "Please send the invoice to [[PERSON|John Smith]], [[ADDRESS|221B Baker Street]], [[LOCATION|London]]. "
            "Bank details: [[ID|DE89 3704 0044 0532 0130 00]], email [[EMAIL|john.smith@example.co.uk]]."
        ),
    ),
    (
        "nothing: meeting",
        (
            "La riunione di domani è alle 10:30 in sala grande. Portate il progetto AB-1234 e le slide. Il budget è di "
            "1234,56 euro e la scadenza è fissata a fine mese. Cordiali saluti."
        ),
    ),
    (
        "nothing: technical",
        (
            "Per installare il pacchetto esegui pip install requests, poi avvia il server sulla porta 8080. Se compare "
            "l'errore 404 controlla la configurazione e riavvia il servizio. L'ordine numero 12345678901 è stato spedito."
        ),
    ),
    (
        "nothing: capital words",
        (
            "Buongiorno a tutti. Allego il Verbale della Riunione e il Piano Operativo. Grazie per la collaborazione, "
            "Cordiali Saluti e Buon Lavoro."
        ),
    ),
    (
        "car sale",
        (
            "Vendo la mia Panda, targa [[PLATE|AB123CD]], a [[PERSON|Tommaso Greco]]. L'altra macchina è una Yaris "
            "([[PLATE|ZZ000ZZ]]) e resta a mia moglie [[PERSON|Ilaria]]."
        ),
    ),
    (
        "bank transfer",
        (
            "Bonifico di 1.200,00 EUR a favore di [[ORG|Officine Meccaniche Brambilla]], IBAN "
            "[[ID|IT28 W800 0000 2921 0064 5211 208]], causale: saldo fattura 118/2026, ordinante [[PERSON|Fabio Serra]]."
        ),
    ),
    (
        "nothing: insurance terms",
        (
            "La Polizza copre i danni accidentali. L'Assicurato deve avvisare la Compagnia entro tre giorni; il Contraente "
            "paga il Premio in due rate. Il Viaggiatore presenta la denuncia di smarrimento allo sportello."
        ),
    ),
    (
        "garage invoice",
        (
            "Tagliando su Fiat Tipo targata [[PLATE|XA418QE]], proprietaria [[PERSON|Noemi Barone]]. Emessa da "
            "[[ORG|Autofficina Testa, Lodi e Figli S.n.c.]], pagamento a 30 giorni."
        ),
    ),
]

# texts written after the rules, only to measure: do not tune the masker on them, write new ones instead
HELD_OUT_TEXTS: list[tuple[str, str]] = [
    (
        "firm of partners",
        (
            "La pratica è seguita da [[ORG|Bellini, Corti e Damiani S.r.l.]] e in appello da [[ORG|Studio Legale Orsini-Vitale e "
            "Associati]]. Referente: avv. [[PERSON|Chiara Orsini]]."
        ),
    ),
    (
        "diary",
        (
            "Oggi pranzo con [[PERSON|Bea]] e suo fratello [[PERSON|Nico]]. Lei comincia a lavorare a [[LOCATION|Pordenone]] "
            "da lunedì, lui invece pensa di lasciare l'università. Devo richiamare [[PERSON|zia Carla]]."
        ),
    ),
    (
        "table with headers in capitals",
        (
            "COGNOME;NOME;TELEFONO;CITTA\n[[PERSON|MORETTI]];[[PERSON|SILVIA]];[[PHONE|3331234567]];[[LOCATION|PARMA]]\n"
            "[[PERSON|DE LUCA]];[[PERSON|ANTONIO]];[[PHONE|3471234567]];[[LOCATION|LECCE]]"
        ),
    ),
    (
        "expenses",
        (
            "data,descrizione,importo,pagato_a\n2026-03-02,affitto marzo,650.00,[[PERSON|Renato Villa]]\n"
            "2026-03-05,spesa settimanale,82.40,supermercato\n2026-03-09,lezioni di piano,120.00,[[PERSON|Sofia Marchetti]]"
        ),
    ),
    (
        "json record",
        (
            '{"cliente": "[[PERSON|Davide Fontana]]", "email": "[[EMAIL|d.fontana@example.com]]", "indirizzo": '
            '"[[ADDRESS|Viale dei Tigli 8]]", "citta": "[[LOCATION|Modena]]", "ordini": 3, "attivo": true}'
        ),
    ),
    (
        "configuration file",
        (
            "DB_HOST=localhost\nDB_PORT=5432\nDB_PASSWORD=[[SECRET|Tr3n0-Lento!77]]\nLOG_LEVEL=info\n"
            "ADMIN_EMAIL=[[EMAIL|admin@example.org]]"
        ),
    ),
    (
        "minutes of a meeting",
        (
            "Presenti: [[PERSON|Alberto Riva]], [[PERSON|Marta Colombo]], [[PERSON|Yusuf Demir]].\nAssente giustificata: "
            "[[PERSON|Colombo Giada]].\n[[PERSON|Riva]] presenta il bilancio. [[PERSON|Demir]] chiede di rinviare il voto."
        ),
    ),
    (
        "medical report",
        (
            "Referto del 14/02/2026. Paziente: [[PERSON|Teresa Longo]], nata il [[DATE|3 giugno 1949]] a [[LOCATION|Matera]], "
            "tessera sanitaria intestata a [[ID|LNGTRS49H43F052K]]. Emoglobina 13,1 g/dL, glicemia 98 mg/dL. "
            "Medico curante: [[PERSON|dott. Sergio Pace]]."
        ),
    ),
    (
        "rental listing",
        (
            "Affitto bilocale in [[ADDRESS|Piazza Santo Stefano 3, interno 12]], [[LOCATION|Ferrara]]. Per visite chiamare "
            "[[PERSON|Lucia]] al [[PHONE|0532 555 0142]] dopo le 18."
        ),
    ),
    (
        "foreign names",
        (
            "Il gruppo di lavoro è formato da [[PERSON|Nguyen Thi Lan]], [[PERSON|Oluwaseun Adeyemi]], "
            "[[PERSON|Katarzyna Wójcik]] e [[PERSON|Li Wei]]."
        ),
    ),
    (
        "accents and apostrophes",
        (
            "Ho scritto a [[PERSON|Niccolò D'Angelo]] e a [[PERSON|Maria José Dell'Orto]], che vivono a "
            "[[LOCATION|Reggio nell'Emilia]]."
        ),
    ),
    (
        "english email",
        (
            "Hi [[PERSON|Priya]],\nplease send the signed copy to [[PERSON|Daniel Okafor]] at [[ORG|Northwind Traders Ltd]], "
            "[[ADDRESS|14 Mill Lane]], [[LOCATION|Leeds]]. His mobile is [[PHONE|+44 7700 900123]].\nThanks,\n[[PERSON|Hannah]]"
        ),
    ),
    (
        "typed in a hurry",
        (
            "senti [[PERSON|giorgio]] domani passa [[PERSON|marco bassi]] a prendere le chiavi, sta in "
            "[[ADDRESS|via mazzini 21]] a [[LOCATION|rimini]] cell [[PHONE|349 1234567]]"
        ),
    ),
    (
        "lost suitcase",
        (
            "Il passeggero [[PERSON|Ettore Valli]] denuncia lo smarrimento di una valigia a [[LOCATION|Catania]]. Numero di "
            "pratica: [[ID|CTA-99120-26]]. Recapito [[PHONE|347 5550198]], email [[EMAIL|e.valli@example.org]]."
        ),
    ),
    (
        "car rental",
        (
            "Noleggio dal 4 al 9 luglio: Renault Clio grigia, targa [[PLATE|KT305UD]], ritirata da [[PERSON|Bruno Salis]] presso "
            "[[ORG|Rent Isola S.r.l.]] di [[LOCATION|Olbia]]. Cauzione 300 euro."
        ),
    ),
    (
        "support ticket",
        (
            "Customer [[PERSON|Grace Whitfield]] (customer ID [[ID|WH-0042817]]) cannot log in since Monday. Call her on "
            "[[PHONE|+44 7700 900456]]. She lives at [[ADDRESS|52 Orchard Road]], [[LOCATION|Bristol]]."
        ),
    ),
    (
        "nothing: house rules",
        (
            "Il Conduttore paga il canone entro il giorno 5. Il Locatore consegna le chiavi e l'Amministratore convoca "
            "l'Assemblea due volte l'anno. Gli Ospiti non parcheggiano nel cortile."
        ),
    ),
    (
        "nothing: recipe",
        (
            "Torta di mele: 300 g di farina, 3 uova, 150 g di zucchero, 2 mele renette. Cuocere a 180 gradi per 45 minuti. "
            "Si conserva due giorni."
        ),
    ),
    (
        "nothing: python code",
        (
            "def total(rows, rate=0.22):\n    net = sum(row['amount'] for row in rows)\n    return round(net * (1 + rate), 2)\n\n"
            "print(total([{'amount': 100}, {'amount': 250.5}]))"
        ),
    ),
    (
        "nothing: measurements",
        (
            "sensor,timestamp,temp_c,humidity\nA1,2026-05-01T08:00:00,21.4,48\nA2,2026-05-01T08:00:00,20.9,51\n"
            "A1,2026-05-01T09:00:00,22.0,46"
        ),
    ),
    (
        "nothing: headings",
        (
            "# Piano della Settimana\n\n## Obiettivi\n- Finire il Capitolo Due\n- Rivedere la Tabella dei Costi\n\n"
            "## Scadenze\nConsegna: 2026-06-30. Versione 2.4.1 del documento."
        ),
    ),
]
