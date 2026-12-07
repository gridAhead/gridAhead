---
name: nap-locate-measures
description: Location proposals for nap-tool records that stage 1 could not locate, via gazetteer lookup and `nap-tool classify propose add`. Use when asked to locate measures of a set and scheme.
version: "0.6"
---

# Locate measures

You read each record's source text, look its names up in the gazetteer, and send location **proposals** to `nap-tool classify propose add`. Code checks every proposal and a human reviews them (ADR-0002, ADR-0008 in `apps/nap_tool/docs/adr/`); your job is faithful reading, nothing more. Vocabulary: `apps/nap_tool/GLOSSARY.md`.

## Setup

1. List the choices with `uv run --project apps/nap_tool nap-tool classify outputs`: one JSON line per set and scheme with a classification output. Ask the user to pick the set, then a scheme of that set, each as a list of choices (`set_id: set_name`, `scheme_id: scheme_name`); skip a question with only one choice and say which one you took. No lines → ask the user to run `classify` first. Then ask for an optional DSO MaStR number and how many chunks to do (default: until done).
2. Run every command from the repo root with `NAP_DATA_DIR` exported in the shell; `gazetteer` reads only the environment, never a `.env` file.
   - `uv run --project apps/nap_tool nap-tool classify propose …`
   - `uv run --project modules/gazetteer gazetteer match …`
3. Take the two stamps for `propose add`: `--model` is your exact model ID from your system prompt; `--skill-version` is the `version` in this file's frontmatter.

Done when you hold set id, scheme id, chunk count, model and version, and `echo $NAP_DATA_DIR` prints a path.

## Loop

Fetch the work list once: `nap-tool classify propose rows --set-id S --scheme-id C [--dso D] > pending.jsonl`, a temporary file (e.g. in your scratchpad), one package per line. Do not print it whole; it can hold tens of thousands of records. Keep a **skip list**: row ids you will not propose for, each with its reason.

Repeat per chunk of 20 lines of the file:

1. **Fetch**: the next 20 lines, e.g. `sed -n '1,20p' pending.jsonl`, then `21,40` and so on.
2. **Read** each package: `measure_name`, `measure_description` and `upstream_grid_node` are the source text; `location_start`, `location_end` and `location_via` are what stage 1 already found; `asset_class` and `grid_level` are stage 1's reading. Collect the location names the text names.
3. **Match**: one `gazetteer match --dso <dso_mastr_nr> NAME [NAME …]` per record, all its names in one call (records of the same DSO may share a call). Each candidate carries its `kind` (`place`, `station` or `plant`), `source`, `municipality` and `district`; judge from these whether it can be what the text names (a `plant` is no substation, a place in another district is likely a namesake). A name that is an accepted station code of the DSO comes back with `station_code` (`code`, `name`) and the gazetteer entries of that name; see *Station codes*. If the gazetteer answers "unknown DSO MaStR number", propose from the text alone, without `candidate`. If it is missing, ask the user to run `gazetteer setup`.
4. **Propose**: per record, write one line with its gap fills and, rarely, a correction (see Rules); a record with neither goes on the skip list. `propose rows` skips a record once it has a proposal, so send everything for a record in that one line. Pipe the chunk's proposal lines in with a quoted heredoc (`<<'EOF'`) to `nap-tool classify propose add --set-id S --scheme-id C --model M --skill-version V`.
5. **Fix**: `propose add` prints one report per input line, matched by its `line` number (`row_id` is null for a malformed line): `"status": "stored"`, or `"status": "rejected"` with a `reason`. Correct each rejected proposal line and resend it once; still rejected → skip list.

A chunk is done when every package in it is `stored` or on the skip list. The run is done at the end of the file or when the chunk count is reached; then write the Summary.

### Proposal line

```json
{"row_id": "1234-56", "locations": [{"role": "start", "name": "Albbruck", "kind": "substation",
  "evidence": {"field": "upstream_grid_node", "quote": "UW Albbruck"}, "candidate": "node/123456"}]}
```

- `role`: per `asset_class`. For `line`: `start`, `end`, `via`. Otherwise: `site` for a station or plant location, `area` for a search area or region. `site` and `area` fill the start location.
- `kind`: `substation`, `switching_station`, `local_substation`, `search_area`, `street_address`, `code` or `place`. A station keyword in the quote decides the station kinds by the stage-1 keyword lists, `locations.types` in `apps/nap_tool/config/classify.yaml` (UW → `substation`, SA → `switching_station`, ONS → `local_substation`, Suchraum → `search_area`). A name without a keyword is a `substation` when it comes from `upstream_grid_node`, its candidate is a station or `match` resolved it as a station code; a short all-caps name that looks like a station code but `match` did not resolve is a `code`; otherwise a `place`.
- `name`: the location without its station keyword ("UW Albbruck" → "Albbruck").
- `evidence`: the source `field` and the `quote` from it, per *Verbatim quote*.
- `candidate`: per *Candidate spelling*.

If `propose add` rejects a line's shape, see "Location proposals" in `apps/docs/content/docs/nap-tool/index.mdx`.

## Rules

- **Fill gaps.** The gap-filling line proposes only roles whose stage-1 column is empty: `start`/`site`/`area` → `location_start`, `end` → `location_end`, `via` → `location_via`. `classify` applies it without review (auto-acceptance). For a power line with a start but no end, propose the end alone.
- **Correct only clear contradictions.** Propose a role whose stage-1 column is filled only when the source text clearly contradicts that value, e.g. a hyphenated compound split in the wrong place ("Kabel Waldshut-Tiengen" read as start "Waldshut", end "Tiengen"). A correction is a conflict: `classify` flags it `llm_proposal_conflict` and applies it only after a human accepts it. `propose add` stores each location column of a line as its own proposal (ADR-0009), so corrections and gap fills may share one line: the gap fills still apply without review. A name equal to the stage-1 value is no correction; leave it out. A filled column that only might be wrong goes into your Summary, not into a correction.
- **Candidate spelling.** When a candidate is the same place or station the text names, differing only in spelling (case, ß/ss, umlauts, hyphens, spacing, station or plant prefix, a qualifier in parentheses such as "Waren (Müritz)"), use the candidate's `name` and set `candidate` to its `ref`. Otherwise write the name as the source spells it and leave `candidate` out.
- **Verbatim quote.** Every location quotes the source span that names it, copied character for character from the field it names; `propose add` rejects a quote it cannot find there.
- **Qualifiers stay.** Ost, West, Nord, Süd, A/B, "2" and similar are part of the name: "UW Musterstadt Ost" → "Musterstadt Ost". A candidate missing the qualifier is a different station; write the source spelling.
- **Station codes.** When `match` returns `station_code` for a name, the code stands for that station: use `station_code.name` (or the spelling of a candidate that is the same station, with its `ref` as `candidate`; never a `ref` of source `station_code`) and keep the code itself as the quote. A code `match` did not resolve, whose station the record or a NAP document of the DSO names outright (e.g. "UW JAGBG: Neubau UW Jagstberg"), goes to `uv run --project apps/nap_tool nap-tool station-codes add` as one line `{"dso_mastr_nr", "code", "name", "evidence"}`, the evidence quoting that text; a person accepts it in the UI. Guesses from the letters alone say so in `evidence` ("inferred: …").
- **Other abbreviations stay as written.** Expand one only when a candidate spells out the same place or station.
- **Numbers are grid objects.** Line, feeder, mast and plant numbers ("Mast 74", "MS 4", "Anlage 218", "Bl. 4512") identify grid objects, not locations; they never become a proposal.
- **No location, no proposal.** When the text names no place, station, street or search area, the record goes on the skip list.
- **Locations only.** Grid level, voltage and asset type belong to stage 1; one that looks wrong goes into your Summary.

## Summary

When the run ends, report to the user: chunks done; proposal lines stored and rejected; the skip list as a count per reason, with a few example row ids each; every rejection reason you could not fix; row ids where stage 1 looks wrong but you sent no correction; patterns you noticed in the source text.
