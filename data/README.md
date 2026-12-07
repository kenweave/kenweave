# Reference data

This folder holds the country list and the language list of the store.

## Country data

`countries.csv` is the country list of the store. Migration `0004_country_rows.sql` loads it into the table `countries`. See "Countries" in [docs/data-model.md](../docs/data-model.md).

### Source

The list comes from the [Countries States Cities Database](https://github.com/dr5hn/countries-states-cities-database) by Darshan Gada, under the [Open Database License (ODbL) 1.0](https://opendatacommons.org/licenses/odbl/1-0/). The copy is an export of 2025-12-18 with the columns `iso2`, `iso3`, `name`, `native`, `translations` and `phonecode`.

Changes to the export, made on 2026-11-18:

- Removed `DD` (East Germany). ISO removed the code in 1990, and the row had no names.
- Added the Dutch names of `BQ` ("Caribisch Nederland") and `XK` ("Kosovo").
- Removed the spaces at the start and end of the values.

`country-aliases.csv` is our own list of names that people write but that the export does not have, for example "USA", "UK" and "Holland". It also has the Hebrew name of Israel without vowel marks.

### Update the list

1. Change `countries.csv` or `country-aliases.csv`.
2. Write a new migration with the next free number:

```bash
.venv/bin/python scripts/build_country_rows.py migrations/<number>_country_rows.sql
```

3. Do not change `0004_country_rows.sql`. A server that applied it refuses a changed file.

The test `test_the_data_migration_matches_the_data_files` compares the files in `data/` with `0004_country_rows.sql`. After an update, change the test so that it compares with the new migration.

## Language data

`languages.csv` is the language list of the store. Migration `0011_language_rows.sql` loads it into the table `languages`. See "Languages" in [docs/data-model.md](../docs/data-model.md).

### Source

The list comes from the [Unicode CLDR](https://cldr.unicode.org/) (Common Locale Data Repository), version 47. The data files of CLDR are under the [Unicode License v3](https://www.unicode.org/license.txt). The license allows use, copy, modification and distribution, also in an open-source project. The copyright and permission notice must stay with the data. The full text is in `LICENSE-unicode-cldr.txt`, which we copied from unicode.org on 2026-11-22. We made the export on the same day.

We read the CLDR data through the Python package [Babel](https://babel.pocoo.org/) 2.18.0 (BSD 3-Clause license), in a throwaway venv. Babel is not a requirement of the store. The script `scripts/export_language_data.py` writes `languages.csv`. The columns are `code`, `iso3`, `name`, `native` and `translations` (the names in `nl` and `he`).

What the list holds, and what it does not hold:

- The list has the 183 ISO 639-1 languages that the English names of CLDR know. It does not have `sh` (retired).
- The code is the ISO 639-1 code. CLDR does not mark the ISO 639-2/T code, so `iso3` comes from the CLDR aliases and from two tables in the script (`B_CODES` and `T_CODES`). The 20 ISO 639-2/B codes, for example `dut`, are aliases in `language-aliases.csv`.
- `native` is empty for 24 languages that CLDR has no locale for.
- We did not use the ISO 639-2 list of the Library of Congress. The site gives no license for the file. We did not use the ISO 639-3 tables of SIL. The terms do not allow a program to redistribute the code set.

`language-aliases.csv` is our own list of words that people write and CLDR does not have. It holds the old codes `iw` (Hebrew), `jw` (Javanese), `in` (Indonesian) and `ji` (Yiddish). It also holds `Ivrit`, `Farsi`, `Flemish`, `Filipino` and the ISO 639-2/B codes.

### Update the list

1. Make a throwaway venv with Babel, and run the export:

```bash
python -m venv /tmp/babel-venv
/tmp/babel-venv/bin/pip install babel==<version>
/tmp/babel-venv/bin/python scripts/export_language_data.py data/languages.csv
```

2. Change `language-aliases.csv` if needed.
3. Write a new migration with the next free number:

```bash
.venv/bin/python scripts/build_language_rows.py migrations/<number>_language_rows.sql
```

4. Do not change `0011_language_rows.sql`. A server that applied it refuses a changed file.
5. Write the new Babel version, the CLDR version and the date in this file.

The test `test_the_data_migration_matches_the_data_files` in `tests/test_languages.py` compares the files in `data/` with `0011_language_rows.sql`. After an update, change the test so that it compares with the new migration.
