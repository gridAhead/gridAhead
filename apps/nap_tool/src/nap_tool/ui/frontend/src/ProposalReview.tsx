// SPDX-FileCopyrightText: 2026 Hendrik Huyskens <https://github.com/henhuy> © Reiner Lemoine Institut
//
// SPDX-License-Identifier: Apache-2.0

import { t } from './i18n'
import { useEffect, useState, type FormEvent, type ReactNode } from 'react'

type Location = { name: string; kind: string; quote: string; candidate: string | null }
type Entry = {
  proposal_id: number; row_id: string; dso_slug: string; asset_type: string; measure_type: string
  measure_name: string; measure_description: string; upstream_grid_node: string
  column: string; stage1: string; locations: Location[]; state: string; created_at: string
}
type Page = { rows: Entry[]; total_rows: number; page_size: number; options: Record<string, string[]> }

const STATES = ['conflict', 'auto-accepted', 'accepted', 'rejected', 'superseded', 'stale']
const SOURCE_FIELDS = ['measure_name', 'measure_description', 'upstream_grid_node'] as const

/** Mark each quote in a source text, matching case and whitespace loosely as the proposal check does. */
function highlight(text: string, quotes: string[]): ReactNode {
  const patterns = quotes.filter(Boolean).map(quote => quote.trim().replace(/[.*+?^${}()|[\]\\]/g, '\\$&').replace(/\s+/g, '\\s+'))
  if (!text || !patterns.length) return text
  return text.split(new RegExp(`(${patterns.join('|')})`, 'gi')).map((part, index) => index % 2 ? <mark key={index}>{part}</mark> : part)
}

function candidateLink(candidate: string | null) {
  if (!candidate) return null
  return /^(node|way|relation)\/\d+$/.test(candidate)
    ? <a href={`https://www.openstreetmap.org/${candidate}`} target="_blank" rel="noreferrer">{candidate}</a>
    : candidate
}

/** The "LLM proposals" tab: lists the proposals of the selected set and scheme and stores decisions one by one. */
export function ProposalReview({ schemeId, setId, onDecided, onView }: { schemeId: number; setId: number; onDecided: () => void; onView: (rowId: string) => void }) {
  const [states, setStates] = useState(['conflict', 'auto-accepted'])
  const [filters, setFilters] = useState<Record<string, string>>({})
  const [page, setPage] = useState(1)
  const [data, setData] = useState<Page | null>(null)
  const [revision, setRevision] = useState(0)
  const [editing, setEditing] = useState<number | null>(null)
  const [error, setError] = useState('')

  useEffect(() => {
    const controller = new AbortController()
    const query = new URLSearchParams({ ...filters, set_id: String(setId), page: String(page) })
    // An empty value matches no state, so unchecking every box shows nothing.
    ;(states.length ? states : ['']).forEach(state => query.append('state', state))
    fetch(`/api/classify/schemes/${schemeId}/proposals?${query}`, { signal: controller.signal })
      .then(async response => { const payload = await response.json(); if (!response.ok) throw new Error(payload.detail || t("Request failed")); setData(payload); setError('') })
      .catch(reason => { if (reason.name !== 'AbortError') setError(reason.message) })
    return () => controller.abort()
  }, [schemeId, setId, states, filters, page, revision])

  async function decide(entry: Entry, decision: string, kind?: string) {
    setError('')
    const response = await fetch(`/api/classify/proposals/${entry.proposal_id}`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ decision, kind }) })
    const payload = await response.json()
    if (!response.ok) { setError(payload.detail || t("Request failed")); return }
    setEditing(null); setRevision(value => value + 1); onDecided()
  }

  function correct(event: FormEvent<HTMLFormElement>, entry: Entry) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const kind = String(form.get('kind'))
    // Only a changed kind is sent, so a via correction keeps each location's own kind.
    void decide(entry, String(form.get('names')), kind === entry.locations[0].kind ? undefined : kind)
  }

  function filterBy(key: string, value: string) { setFilters({ ...filters, [key]: value }); setPage(1) }
  const selects: [string, string, string[]][] = [
    ['dso', t("DSO"), data?.options.dso_slug || []], ['asset_type', t("Asset type"), data?.options.asset_type || []],
    ['measure_type', t("Measure type"), data?.options.measure_type || []], ['column', t("Location column"), ['start', 'end', 'via']],
    ['kind', t("Kind"), data?.options.kind || []],
  ]

  return <>
    <div className="classify-filters">
      <fieldset className="proposal-states"><legend>{t("State")}</legend>{STATES.map(state => <label key={state}><input type="checkbox" checked={states.includes(state)} onChange={event => { setStates(event.target.checked ? [...states, state] : states.filter(item => item !== state)); setPage(1) }} />{state}</label>)}</fieldset>
      {selects.map(([key, label, options]) => <label key={key}><span>{label}</span><select value={filters[key] || ''} onChange={event => filterBy(key, event.target.value)}><option value="">{t("All ")}</option>{options.map(value => <option key={value} value={value}>{value}</option>)}</select></label>)}
    </div>
    {error && <p className="harmonize-feedback error" role="alert">{t(error)}</p>}
    {data ? <>
      <div className="harmonize-result-table-wrap"><table className="harmonize-result-table proposal-table">
        <thead><tr>{[t("DSO"), t("Row"), t("Source text"), t("Column"), t("Stage 1"), t("Proposal"), t("Candidate"), t("State"), t("Created"), t("Decision"), t("Details")].map(label => <th key={label}>{label}</th>)}</tr></thead>
        <tbody>{data.rows.map(entry => {
          const quotes = entry.locations.map(location => location.quote)
          const open = !['superseded', 'stale'].includes(entry.state)
          const verdict = entry.state === 'conflict' || entry.state === 'auto-accepted'
          return <tr key={entry.proposal_id}>
            <td>{entry.dso_slug}</td><td>{entry.row_id}</td>
            <td>{SOURCE_FIELDS.filter(field => entry[field]).map(field => <div key={field}><small>{field}: </small>{highlight(entry[field], quotes)}</div>)}</td>
            <td>{entry.column}</td><td>{entry.stage1}</td>
            <td>{entry.locations.map((location, index) => <div key={index}>{location.name} <small>({location.kind})</small></div>)}</td>
            <td>{entry.locations.map((location, index) => <div key={index}>{candidateLink(location.candidate)}</div>)}</td>
            <td className={`proposal-${entry.state}`}>{entry.state}</td><td>{entry.created_at.slice(0, 16).replace('T', ' ')}</td>
            <td>{editing === entry.proposal_id
              ? <form className="proposal-correction" onSubmit={event => correct(event, entry)}>
                <input name="names" aria-label={t("Corrected names, separated by ;")} defaultValue={entry.locations.map(location => location.name).join('; ')} autoFocus />
                <select name="kind" aria-label={t("Kind")} defaultValue={entry.locations[0].kind}>{(data.options.kind || []).map(kind => <option key={kind} value={kind}>{kind}</option>)}</select>
                <button type="submit">{t("Save")}</button><button type="button" onClick={() => setEditing(null)}>{t("Cancel")}</button>
              </form>
              : open && <div className="proposal-actions">
                {verdict && <><button type="button" onClick={() => void decide(entry, 'accept')}>{t("Accept")}</button><button type="button" onClick={() => void decide(entry, 'reject')}>{t("Reject")}</button></>}
                <button type="button" onClick={() => setEditing(entry.proposal_id)}>{t("Correct")}</button>
              </div>}</td>
            <td><button type="button" onClick={() => onView(entry.row_id)}>{t("View")}</button></td>
          </tr>
        })}{data.rows.length === 0 && <tr><td colSpan={11}>{t("No matching proposals.")}</td></tr>}</tbody>
      </table></div>
      <div className="harmonize-result-pager"><span>{data.total_rows} {t("  rows ·  ")}{page} {t("  page")}</span><button type="button" disabled={page <= 1} onClick={() => setPage(value => value - 1)}>{t("Previous page")}</button><button type="button" disabled={page * data.page_size >= data.total_rows} onClick={() => setPage(value => value + 1)}>{t("Next page")}</button></div>
    </> : <p>{t("Loading results…")}</p>}
  </>
}
