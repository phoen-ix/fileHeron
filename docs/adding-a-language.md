# Adding a language

file:Heron ships English and German, German in two forms of address ("Sie" and
"du"). This page is the whole procedure for a third language, or for a second
form of address in an existing one.

A language may start out **partial**. Every part falls back to English text by
text: a missing page text, a missing mail and a missing phrase are shown in
English, nothing breaks. `scripts/language_report.py` lists what is still
missing at any time:

```bash
python3 scripts/language_report.py fr            # what French still lacks
python3 scripts/language_report.py fr --strict   # the same, exit 1 while anything is missing
```

Each of the three parts has **one list** of its languages. Pickers, date
formats, types and the checks are read from that list, so there is nothing
else to find.

## 1. Server

1. `backend/app/models/user.py`: add the code to the `Locale` enum. This is
   what an account's language may be. No migration is needed (the column holds
   the code as text).
2. `backend/app/languages.py`: add a `Language(...)` entry with the language's
   own name and its Babel locale (dates and numbers). Set `complete=False`
   until the report says nothing is missing; the checks that demand every mail
   then skip the language instead of failing for each file.
3. `backend/app/templates/email/<code>/`: copy `en/` and translate.
   - `subjects.json`: the subject of each mail.
   - `phrases.json`: short texts the server words itself (an alert's
     sentence, a scheduled task's name, "unknown").
   - `<mail>.txt.j2` and `<mail>.html.j2`: the mails. Keep every `{{ ... }}`
     and `{% ... %}` as it is.
4. Two request shapes name a field per language and are pinned by
   `tests/test_languages_one_list.py`, which fails until they match:
   `schemas/legal_settings.py` (the imprint and privacy text, one field
   `html_<code>` per language; `routers/branding.py` and
   `routers/admin/settings/` read and write them) and `schemas/setup.py` (the
   wizard's `locale`).

## 2. Web app

1. `frontend/src/i18n/locales/<code>.json`: copy `en.json` and translate. Keep
   every `{name}` placeholder and the ` | ` that separates singular from
   plural. A literal `@` is written `{'@'}`.
2. `frontend/src/i18n/index.ts`: add the entry to `LANGUAGES` (code, own name,
   two-letter label, `Intl` tag, how a date's month is written).
3. `frontend/src/types/api.ts`: add the code to `Locale` (it mirrors the
   server's enum; `backend/tests/test_frontend_api_types.py` compares them).

## 3. Desktop client

1. `client/src/fileheron_client/locales/<code>.json`: copy `en.json` and
   translate. Placeholders are `{name}`.
2. `client/src/fileheron_client/i18n.py`: add the entry to `LANGUAGES`.

The client is released on its own (`client-v*`), so a language reaches it with
the next client release.

## A second form of address

A form of address is not a second language. It is stored beside the language
(`users.formality`; the instance's default is the setting
`branding.informal_default`) and served as an **overlay**: a file or directory
that holds only the texts that differ, named after the language and the form
(`de-du`). Everything else falls through to the language itself.

- Server: `templates/email/<code>-<form>/` with the mails, `subjects.json` and
  `phrases.json` entries that differ, and `informal="<code>-<form>"` plus the
  two picker names on the `Language` entry.
- Web app: `locales/<code>-<form>.json` and the `informal` field of the
  `LANGUAGES` entry.
- Desktop client: `locales/<code>-<form>.json` and the `informal` field.

The checks require that an overlay holds only texts its language has, and only
where the wording differs.

## Checks

```bash
python3 scripts/language_report.py <code> --strict
make lint && make test            # includes the language pins
cd frontend && npm run build && npm run test
cd client && pytest
```

Then set `complete=True` in `backend/app/languages.py`, and look at the result
once in a browser: sign in, switch the language under Account, open a share,
and read one mail in the mail log.
