# Masking examples on the demo

Real output of the masker on the files of [demo/second_brain](../demo/second_brain). Every value in the demo is
invented. The placeholders are numbered per session, so the same value always gets the same placeholder.

The levels come from [demo/second_brain/.ombria.toml](../demo/second_brain/.ombria.toml).

## 1. A file at level 3: the note in CONTEXT.md

Source: [CONTEXT.md](../demo/second_brain/CONTEXT.md), level 3 (masked).

What the model receives:

```text
# Current context (2026<BIRTH_DATE_1>

- Week focus: finish the budget for 2027 and book the flights to <LOCATION_1>.
- <PERSON_1> (university friend) visits on 9 January: dinner at Casa Verde, table for four.
- <PERSON_2>, <PERSON_3>'s mother, has a birthday on 8 January: a gift is still missing.
- Money: the car insurance renews on 2027-02-03, about 412 EUR. IBAN for the transfer: <IBAN_1>.
- Work: invoice for November to send to <EMAIL_1>, contact <PERSON_4>.
```

Things to notice:

- The **dates and amounts stay as they are**: a renewal date and an amount are not private, so the model can use them.
- The date in the title is the exception: the detector cuts it and takes the end for a birth date. It is safe, but the
  title is wrong for the model.
- Lisbon is masked as a `LOCATION`. That is a choice of the detector: it is safe, but it hides a place that is not a secret.
- Casa Verde, a restaurant, stays in clear: it is not private.

## 2. A table at level 3: the bank statement

Source: [bank_nov2026.csv](../demo/second_brain/2_Management/spending/bank_nov2026.csv), level 3 (masked).

```text
Date,Description,Amount,Account,Counterparty IBAN
2026-11-02,Rent November,-950.00,<IBAN_1>,<IBAN_2>
2026-11-03,Salary <ORG_1>,2850.00,<IBAN_1>,<IBAN_3>
2026-11-05,<ORG_2> groceries,-62.40,<IBAN_1>,
2026-11-09,<ORG_3>,-34.00,<IBAN_1>,
2026-11-12,Transfer to savings,-500.00,<IBAN_1>,<IBAN_4>
2026-11-18,<ORG_4>,-18.50,<IBAN_1>,
2026-11-21,<ORG_5>,-58.30,<IBAN_1>,
2026-11-27,Book Corner,-24.90,<IBAN_1>,
2026-11-29,Dinner with <PERSON_5>,-71.00,<IBAN_1>,
```

The IBANs are replaced, but the **amounts and dates are kept**, so "how much did I spend in November" still works.
Most shops are masked as organizations (`Green Market`, `Gym Lakeview Fit`, `Pharmacy Lakeview`, `Fuel Northside`):
the detector is cautious with names it does not know, so it masks more than strictly needed. `Book Corner` stays in
clear.

## 3. A table at level 2: structure only

Source: [subscriptions.csv](../demo/second_brain/2_Management/subscriptions.csv), level 2 (structure only). The model
gets this card, produced by the app's own function `structure_card`. No value is shown.

```text
table 2_Management/subscriptions.csv: structure only, the values are not shown
dialect: {"delimiter":",","quoteChar":"\"","header":true,"encoding":"utf-8"}
rows: 4
columns: 4
fields (Table Schema):
  {"name":"Service","type":"string"}
  {"name":"Monthly cost","type":"number","decimalChar":"."}
  {"name":"Renewal","type":"date","format":"%Y-%m-%d"}
  {"name":"Account email","type":"string"}
missingValues: [""]
empty cells: Service 0, Monthly cost 0, Renewal 0, Account email 0
```

With this card the model knows that `Monthly cost` is a number and `Renewal` a date, so it can write a script that sums
the costs. The script runs on this computer, and only its result leaves it.

The same kind of card for the bank statement (level 3 in the demo) would show only the structure: 9 rows, 5 columns,
and 6 empty `Counterparty IBAN` cells.

## 4. A note at level 1: hidden

Source: [2026-12-18.md](../demo/second_brain/1_Inbox/diary/2026-12-18.md), level 1 (hidden). The model gets nothing:
`ls` does not list the file, `read` answers that it does not exist, and `grep` skips it.

## 5. Round trip: what the model says and what you see

The model never sees the real value, only the placeholder. When it answers, the placeholder is turned back into the
value on this computer.

```text
you wrote:      Money: IBAN for the transfer: GB82 WEST 1234 5698 7654 32, invoice to accounts@brightwell.example.com, contact Jonas Berg.
sent:           Money: IBAN for the transfer: <IBAN_1>, invoice to <EMAIL_1>, contact <PERSON_1>.
model answers:  Send the invoice to <EMAIL_1> and the transfer to <IBAN_1>.
you see:        Send the invoice to accounts@brightwell.example.com and the transfer to GB82 WEST 1234 5698 7654 32.
```

## Known limits seen on the demo

These are the errors we found while preparing the examples. They are not fixed here:

- `# Current context (2026-12-20)` in [CONTEXT.md](../demo/second_brain/CONTEXT.md) becomes
  `# Current context (2026<BIRTH_DATE_1>`: the date is cut and its end is taken for a birth date. The masking is safe
  but the text is wrong for the model.
- Some shop names and places that are not private are masked as a whole (`Gym Lakeview Fit`, `Pharmacy Lakeview`,
  `Lisbon`). Nothing private is leaked, but the model loses context.
- A bank name written alone (`Banca Fittizia`) and a first name alone in a table cell (`Sara`) can still pass in clear;
  see the benchmark in the [README](../README.md#how-good-is-the-masking).
