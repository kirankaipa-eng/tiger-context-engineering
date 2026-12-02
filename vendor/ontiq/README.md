# ontiq binary

`ontiq-develop.zip` holds a prebuilt ontiq engine: the binary `ENGINE=ontiq` runs (`ONTIQ_BIN`) and that
`python -m insurance_context.biossie --ontiq` validates converted models with.

| | |
|---|---|
| Built from | ontiq `develop` at `4a55489` (2026-12-01) |
| Platform | x86_64 Linux (glibc) |
| Contents | `dist/ontiq-4a554896-x86_64-linux.tar.gz`: `bin/ontiq` and `lib/libduckdb.so`, with its `.sha256` |
| zip SHA-256 | `5c2da849df96d21703591ef66ea288b283ed270b7267c0a677250c339c442bbe` |
| tar.gz SHA-256 | `ff09063308b7bea6f63532aae9a8c71e25a76c0d7ceff11803745f793e506e82` |

## Use

```bash
unzip vendor/ontiq/ontiq-develop.zip -d /tmp/ontiq
tar -xzf /tmp/ontiq/dist/ontiq-4a554896-x86_64-linux.tar.gz -C /tmp/ontiq
export ONTIQ_BIN=/tmp/ontiq/ontiq-4a554896-x86_64-linux/bin/ontiq
export LD_LIBRARY_PATH=/tmp/ontiq/ontiq-4a554896-x86_64-linux/lib
$ONTIQ_BIN --version
```

## Power BI semantics

This build does not yet have the two opt-ins the converter writes by default to match Power BI
(`compose.unreachable: repeat` and `window_cells: calendar`). Until a build that has them replaces this one,
convert models with Power BI semantics off, or ontiq refuses the model:

```bash
python -m insurance_context.biossie <capture dir> --out <capture dir>/ontiq --ontiq "$ONTIQ_BIN" --no-powerbi-semantics
```

With them off, a formula part that cannot reach a column asked by refuses instead of repeating, and a window
shows only the periods that have rows (docs/powerbi/ONTIQ_SPEC.md).
