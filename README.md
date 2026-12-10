# Open Chamber

Open Chamber tracks Czech parliamentary proceedings for legislative monitoring. It brings bills, amendments, committee and plenary agendas, votes, source documents and thematic assessments into one workspace.

The project reads official Chamber of Deputies and Senate sources, including open-data exports, registers, agendas, transcripts and the [Parliament's open-data portal](https://www.psp.cz/sqw/hp.sqw?k=1300). Records retain their source links. Preliminary observations and incomplete coverage are explicitly identified in the application.

This technical review snapshot includes the current workspace, ingestion, evidence processing, schema and scheduling implementation. It ships with inert hosted configuration and a separate local fixture UI.

## Run locally

Use Python 3.12 and Node.js 24. This fixture mode binds to loopback and uses no production credentials.

```bash
PSP_FOUNDATION_UI=true node scripts/build-frontend.mjs
python tests/serve_ui.py --workspace
```

In PowerShell, run `$env:PSP_FOUNDATION_UI = 'true'` before the Node command. Open [http://127.0.0.1:8765](http://127.0.0.1:8765).

## Run the checks

```bash
python -m pip install -r scraper/requirements.txt -r tests/requirements.txt
python -m pytest -q
npm ci --ignore-scripts
node --test tests/frontend.test.cjs tests/workspace.test.cjs tests/static-output.test.cjs
node tests/database.test.mjs
```

The database test uses an ephemeral PGlite database. See [architecture, configuration and source coverage](docs/DEVELOPMENT.md) for the application boundaries and ways to inspect the ingestion plan offline.

- [Data model, storage and security](docs/DATA-AND-SECURITY.md)
- [Synchronisation, limits and observed failures](docs/OPERATIONS.md)
- [Linked parliamentary data and provenance](data/README.md)

## Contributing

Use [CONTRIBUTING.md](CONTRIBUTING.md) to submit changes and give explicit permission before integration. See the [maintenance guide](docs/MAINTENANCE.md) for snapshot updates and patch transfer.

The Open Chamber source is published for technical review. No general open-source licence is granted. Public access permits viewing and forking through GitHub under its terms. Further use or redistribution requires applicable rights or separate permission. Third-party dependencies and source materials retain their own terms.
