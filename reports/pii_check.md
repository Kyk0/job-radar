# Contact data that is left

Written by `python reports/pii_check.py report`. Scan of 2026-12-27 10:38.

## 1. Full scan with other patterns than the cleaning uses

Read: 441,940 descriptions, 46,565 raw files (11.9 GB unpacked) and 13 groups of short columns.
A hit is a candidate, not a finding: `x@media` in a style sheet is a hit too. A random sample of the hits was judged one by one.

| Where | Kind | Hits | Rows or files with a hit | Judged | Really a person's contact data |
|---|---|--:|--:|--:|--:|
| descriptions | email | 543 | 450 | 543 | 0 |
| descriptions | email spelled out | 211 | 211 | 211 | 0 |
| descriptions | email without ending | 32 | 32 | 32 | 0 |
| descriptions | phone, certain | 1 | 1 | 1 | 0 |
| descriptions | phone, local | 2,354 | 1,988 | 60 | 0 |
| descriptions | phone, near | 77 | 76 | 30 | 0 |
| raw files | @ of a file or package | 37,597 | 2,752 | 40 | 0 |
| raw files | contact link | 4 | 4 | 4 | 0 |
| raw files | email | 7,347 | 1,089 | 33 | 0 |
| raw files | email spelled out | 214 | 2 | 214 | 0 |
| raw files | email without ending | 48 | 9 | 48 | 0 |
| raw files | phone, certain | 785 | 138 | 25 | 0 |
| raw files | phone, near | 21,787 | 4,725 | 60 | 0 |
| short columns | @ of a file or package | 1 | 1 | 1 | 0 |
| short columns | email | 2 | 1 | 2 | 0 |
| short columns | email spelled out | 2 | 2 | 2 | 0 |
| short columns | phone, certain | 8 | 2 | 8 | 0 |
| short columns | phone, near | 53 | 4 | 53 | 0 |

Besides these samples, every distinct number that stands beside a word like phone, call or contact, or starts with a plus, was judged (1 in the descriptions, 94 in the raw files).
This list showed three mobile numbers of contact persons in two raw files. They were removed after it. The hits were judged in that scan; the counts above are from the next one, after the removal.
Raw emails: judged were the 33 hits with something before the @ that could be a mailbox. They are the author line of an open-source script (15 files), a masked captcha text, a booking page of a company, code and a key.
The other raw email hits are style sheets, script names and sentences like “we only write from @company.example”. In the descriptions all 543 are of the last kind or names of social media accounts.
The 210 descriptions with a spelled-out address show one security mailbox of a company. One company in the source register has a job mailbox as its name.
Numbers of companies are still there in at least 15 raw files: switchboards, hotlines and fax numbers in footers and scripts.

## 2. Samples that were read

The reader saw every place of a text with an @, a long number or a capitalised word that is a first name or no common word, with its surroundings. In raw files only names with a first name of the list were shown, and very long files were cut. Text without any of these was not read. The reader was the AI agent that wrote the cleaning, not a second person.

| Sample | Emails | Phones | Names of contacts, recruiters, managers | Names of other people |
|---|--:|--:|--:|--:|
| 300 descriptions at random, before the last rules (seed 5; the view did not yet mark national phone numbers) | 0 | 0 | 1 | not counted |
| 183 descriptions by platform and language, before (seed 5; the view did not yet mark national phone numbers) | 0 | 0 | 3 | not counted |
| 110 raw files by platform, before (seed 5; the view did not yet mark national phone numbers) | 0 | 0 | 6 | not counted |
| 300 descriptions at random (seed 9) | 0 | 0 | 0 | 8 |
| 185 descriptions by platform and language (seed 9) | 1 | 0 | 2 | 4 |
| 110 raw files by platform (seed 9) | 0 | 0 | 3 | 10 |
| 300 descriptions at random (seed 23) | 0 | 0 | 2 | 9 |
| 177 descriptions by platform and language (seed 23) | 0 | 0 | 1 | 5 |
| 110 raw files by platform (seed 23) | 0 | 0 | 3 | 8 |
| 300 descriptions at random, final rules (seed 31) | 0 | 0 | 1 | 12 |
| 177 descriptions by platform and language, final rules (seed 31) | 0 | 0 | 2 | 4 |
| 110 raw files by platform, final rules (seed 31) | 0 | 0 | 4 | 7 |

Share with contact data left, from the last sample of each kind. Only the plain sample estimates all descriptions. The other two take about the same number from every platform, so small platforms weigh more than in the data:

* 300 descriptions at random, final rules (seed 31): contact data left in 1 of 300 (0.3 %, 95 % interval 0.1 to 1.9 %).
* 177 descriptions by platform and language, final rules (seed 31): contact data left in 2 of 177 (1.1 %, 95 % interval 0.3 to 4.0 %).
* 110 raw files by platform, final rules (seed 31): contact data left in 4 of 110 (3.6 %, 95 % interval 1.4 to 9.0 %).

## 3. Did cleaning change anything else?

After each pass over the raw files every stored capture was parsed again and compared with the parse of the file it replaced. In the last full pass 52,367 captures were read and the 1,082 whose file had changed were compared: 0 different jobs. The later change of two files was checked in the same way: 0 different.

Both sides of this comparison go through the present rules, so a title or place that a rule damages in both would not show. Such damage was looked for by counting the marks: 6 jobs have “[phone removed]” inside a place (a postcode or a street) and 1 old title has “[name removed]”. Their originals are gone.

In raw pages the rules also hit things that are no contact data: parts of icon drawings, coordinates and labels of contact forms. The parsers do not read these.

## 4. What can still be there

* **The data is not free of names.** What the reader still found are mostly first names of recruiters, team leads or colleagues in running text (“… will contact you within 2 days”), and now and then a full name in a rare language.
* Founders, managers named in company portraits, authors of quotes, photographers and doctors on hospital pages were not a target and are still there.
* Names inside file names of photos and inside links of raw pages, if the text beside them no longer has the name.
* Phone numbers of companies in raw pages, and any spelling of a number or address that neither the rules nor the scan know. Each of the last three scans found a few new spellings.
* The git history had six phone numbers from real adverts in an old test. They were replaced by made-up ones on 27 December.
* The reader was the same AI agent that wrote the rules. A second reader could find more.
