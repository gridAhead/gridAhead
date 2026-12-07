<!--
SPDX-FileCopyrightText: 2026 Jonathan Amme <https://github.com/nesnoj> © Reiner Lemoine Institut
SPDX-FileCopyrightText: 2026 Hendrik Huyskens <https://github.com/henhuy> © Reiner Lemoine Institut
SPDX-FileCopyrightText: 2026 Chenyan Ye <https://github.com/yechenyan> © Reiner Lemoine Institut

SPDX-License-Identifier: Apache-2.0
-->

# nap-tool

Collects the Netzausbaupläne of German distribution system operators, turns their measure
tables into one reviewed, harmonized and classified dataset. Canonical terms are English;
German terms that appear in the source data are given as _source term_.

## Sources

**NAP** (Netzausbauplan):
A grid expansion plan a DSO publishes under § 14d EnWG, listing its planned grid measures.
_Avoid_: Ausbauplan, expansion report

**NAP round**:
One publication cycle of NAPs, identified by its year (e.g. the NAP 2026 round).
_Avoid_: NAP year, edition

**DSO**:
A distribution system operator that publishes a NAP.
_Source term_: VNB (Verteilnetzbetreiber)
_Avoid_: provider, operator, Netzbetreiber

**VNBdigital**:
The public portal where DSOs upload their NAP documents; the only source `discover` reads.

**Document**:
One source file a DSO published for a NAP round, in one of several document kinds.
_Avoid_: file, upload, PDF (as a general term)

**Upload slot**:
The VNBdigital slot a document was uploaded to: NAP report, measure list or compact sheet.
Stored as `document.source_type` (`report`, `measures`, `compact`).
_Source term_: NETZAUSBAUPLAN, NETZAUSBAUPLAN_MASSNAHMEN, NETZAUSBAUPLAN_KOMPAKT
_Avoid_: document type (clashes with table type)

**NAP report**:
The PDF document of a NAP: prose plus tables.

**Measure list**:
The spreadsheet document of a NAP with one row per measure.
_Source term_: Maßnahmenplan, Maßnahmenliste

**Compact sheet**:
The spreadsheet document summarizing a NAP as a cross table of grid level, period and category.
_Source term_: Datenblatt vnbdigital.de, Kompaktdarstellung

**Compact sheet check**:
Comparing the totals of a DSO's classified records with the figures of its compact sheet.
_Avoid_: aggregate check, reconciliation

**Markdown conversion**:
A Markdown rendering of a NAP report, used as a source of its tables.

## Tables and review

**Extracted table**:
One table taken unchanged from a document by one extraction tool.

**Extraction tool**:
The method that produced an extracted table (docling, llmPDF, xlsx, markdown).
_Avoid_: extractor, parser

**Extract review**:
The human check of an extracted table, yielding an optional corrected copy.

**Table type**:
The kind of content an extracted table holds, e.g. Maßnahmentabelle or Regionale Szenarioparameter.

**Table type assignment**:
Giving an extracted table its table type.
_Avoid_: classification, table classification

**Cleaning**:
Turning a reviewed table into typed, unit-normalized columns with a header row and deleted rows.

**Clean review**:
The human check of a cleaned table, yielding an optional corrected copy.

**Confirmed**:
The state of an extract or clean review a human has accepted as correct.
_Avoid_: approved, accepted

**Selected**:
The version that counts for sets: one document per DSO and NAP round, one cleaning per table.
_Avoid_: active, current

**Archived**:
An extracted table hidden from review and sets but kept.
_Avoid_: deleted, ignored

## Harmonization

**Set**:
The scope of a harmonized table: one table type, a selection of DSOs and of NAP rounds.
_Avoid_: harmonization set (in prose), selection

**Scheme**:
A reusable list of target fields and the source columns mapped to each.
_Avoid_: schema, column mapping

**Target field**:
One column of the harmonized table, defined in a scheme.
_Avoid_: harmonized column, field (alone)

**Field source**:
A column of one extracted table that feeds a target field.

**Harmonized table**:
The table produced from a set and a scheme: all records in the scheme's columns.
_Avoid_: harmonized output, merged table

## Classification

**Classification**:
Deriving standardized attributes (record type, asset type, grid level, location, quality)
for each record of a harmonized table.
_Avoid_: categorization; never use for table type assignment

**Record**:
Any kept row of a measure table: a measure, a collective measure or an overview record.
_Avoid_: measure (for the umbrella), row (in prose)

**Measure**:
A record describing one single grid project.
_Source term_: Maßnahme
_Avoid_: project

**Collective measure**:
A record bundling many small projects into one lump-sum entry.
_Source term_: Sammler, pauschal, Kleinstmaßnahmen

**Overview record**:
A record summarizing or referencing other records, e.g. a total per grid level.

**Asset code**:
A three-digit code of the NAP 2026 measure lists naming the affected equipment and grid level.
_Source term_: Betriebsmittel-Zuordnungscode

**Planning horizon**:
The period in which a record's need falls: T+5 (to 2030), T+10 (2031–2035) or target grid
(Zielnetz, 2036–2045).
_Source term_: Planungshorizont
_Avoid_: period, year (when meaning the horizon)

**Subgrid area**:
A named part of a DSO's grid for which the DSO reports its needs separately.
_Source term_: Teilnetzgebiet
_Avoid_: region, Teilnetz

**Grid level**:
A voltage level or transformation level of the grid: EHV, EHV/HV, HV, HV/MV, MV, MV/LV, LV.
_Source term_: Netzebene, Spannungsebene

**Proposal**:
A value suggested by an AI for one attribute of a record's classification (e.g. its start
location), with a verbatim quote from the source as evidence, that takes effect only after
automatic checks or human review. Each attribute of a record is proposed, checked and reviewed
on its own.
_Avoid_: suggestion, AI result, reading

**Conflicting proposal**:
A proposal that would replace a location found by the stage-1 rules with a different name;
it takes effect only after a human accepts it.

**Auto-accepted proposal**:
An unreviewed proposal that takes effect without human review because it only fills an
attribute the stage-1 rules left empty.

**Superseded proposal**:
An unreviewed proposal replaced by a newer proposal for the same attribute of the same record.

**Stale proposal**:
A proposal whose record's source text changed after it was made.

**Audit sample**:
A random selection of automatically accepted proposals that a human checks to measure their
accuracy.
_Avoid_: spot check, gold sample (for the sample itself)

## Reference data

**DSO area**:
The territory a DSO serves, without distinction of grid level.
_Source term_: Netzgebiet
_Avoid_: service area, DSO polygon, grid area

**Gazetteer**:
The lookup of all place, station and plant names in the municipalities each DSO area overlaps.
_Avoid_: candidate table, name index

**Place**:
A named municipality, settlement or part of one: city, town, village, suburb, hamlet, locality.
_Source term_: Gemeinde, Ortslage
_Avoid_: location (for this narrower sense)

**Municipality**:
The smallest administrative unit; it ties gazetteer entries to the DSO areas that overlap it.
_Source term_: Gemeinde
_Avoid_: commune, town (for the unit)

**Station**:
A named substation, switching station or local substation in the grid.
_Avoid_: plant, site

**Plant**:
A named power plant, e.g. a wind farm, solar park or thermal power station.
_Avoid_: station, generator

**Station code**:
A DSO's short identifier for one of its stations, as used in its NAP, e.g. JENF for Jenfeld.
A code means something only together with its DSO: two DSOs may use the same code for
different stations.
_Avoid_: abbreviation, Kürzel (for the identifier)

**Accepted station code**:
A station code a human has agreed stands for the named station; only accepted codes are
resolved when names are looked up in the gazetteer.
_Avoid_: confirmed station code

**Rejected station code**:
A station code a human has judged not to stand for the named station; it is kept so the same
reading is not proposed again.

**Candidate**:
One gazetteer entry returned as a possible spelling or identity of a queried name.
_Avoid_: match, hit
