// SPDX-FileCopyrightText: 2026 Hendrik Huyskens <https://github.com/henhuy> © Reiner Lemoine Institut
//
// SPDX-License-Identifier: Apache-2.0

import { t } from './i18n'
import { useEffect, useMemo, useState } from 'react'
import { Check, X } from 'lucide-react'

type Status = 'proposed' | 'accepted' | 'rejected'
const STATUS_LABELS: Record<Status, string> = { proposed: "Proposed", accepted: "Accepted", rejected: "Rejected" }
type StationCode = {
  id: number, dso_mastr_nr: string, dso_name: string | null, code: string, name: string,
  evidence: string, status: Status, reviewed_at: string | null,
}

// Review of the DSO station codes the gazetteer resolves once accepted (ADR-0010).
export function StationCodes() {
  const [codes, setCodes] = useState<StationCode[]>([])
  const [dso, setDso] = useState('')
  const [status, setStatus] = useState<Status | ''>('proposed')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    fetch('/api/station-codes')
      .then(async (response) => { if (!response.ok) throw new Error(); setCodes(await response.json() as StationCode[]) })
      .catch(() => setError(t("Could not load station codes")))
  }, [])

  const dsos = useMemo(() => [...new Map(codes.map((code) => [code.dso_mastr_nr, code.dso_name ?? code.dso_mastr_nr]))], [codes])
  const shown = codes.filter((code) => (!dso || code.dso_mastr_nr === dso) && (!status || code.status === status))

  // A rename saves on blur without locking the buttons, so a click on Accept right after
  // editing the name still lands.
  async function review(code: StationCode, change: { status?: Status, name?: string }) {
    const lock = change.status !== undefined
    if (lock) setBusy(true)
    setError('')
    try {
      const response = await fetch(`/api/station-codes/${code.id}`, {
        method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(change),
      })
      const result = await response.json() as StationCode & { detail?: unknown }
      if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : '')
      setCodes((current) => current.map((item) => item.id === result.id ? result : item))
    } catch (reason) { setError(reason instanceof Error && reason.message ? reason.message : t("Could not save station code")) }
    finally { if (lock) setBusy(false) }
  }

  function rename(code: StationCode, value: string) {
    const name = value.trim()
    if (name && name !== code.name) void review(code, { name })
  }

  return <section className="settings-card" aria-label={t("Station codes")}>
    <div className="settings-section-heading"><div><h2>{t("Station codes ")}<span className="pane-count">{shown.length}</span></h2><p>{t("Accept the codes that stand for the named station; only accepted codes are resolved in the gazetteer.")}</p></div></div>
    <div className="settings-create">
      <label htmlFor="station-code-dso">{t("DSO")}</label>
      <select id="station-code-dso" value={dso} onChange={(event) => setDso(event.target.value)}>
        <option value="">{t("All DSOs")}</option>
        {dsos.map(([key, name]) => <option key={key} value={key}>{name}</option>)}
      </select>
      <label htmlFor="station-code-status">{t("Status")}</label>
      <select id="station-code-status" value={status} onChange={(event) => setStatus(event.target.value as Status | '')}>
        <option value="">{t("All")}</option>
        {Object.entries(STATUS_LABELS).map(([value, label]) => <option key={value} value={value}>{t(label)}</option>)}
      </select>
    </div>
    {error && <p className="review-error" role="alert">{error}</p>}
    <div className="settings-types">
      {shown.map((code) => <div className="settings-type station-code" key={code.id}>
        <div>
          <strong>{code.code}</strong>
          <input key={code.name} defaultValue={code.name} disabled={busy} aria-label={t("Station name for {0}", code.code)}
            onBlur={(event) => rename(code, event.target.value)}
            onKeyDown={(event) => { if (event.key === 'Enter') event.currentTarget.blur() }} />
          <small>{code.dso_name ?? code.dso_mastr_nr} · {t(STATUS_LABELS[code.status])} · {code.evidence}</small>
        </div>
        <div className="settings-set-row-actions">
          <button type="button" className={code.status === 'accepted' ? 'settings-primary' : undefined} disabled={busy || code.status === 'accepted'} onClick={() => void review(code, { status: 'accepted' })} aria-label={t("Accept {0}", code.code)}><Check size={13} /> {t(" Accept")}</button>
          <button type="button" disabled={busy || code.status === 'rejected'} onClick={() => void review(code, { status: 'rejected' })} aria-label={t("Reject {0}", code.code)}><X size={13} /> {t(" Reject")}</button>
        </div>
      </div>)}
      {!shown.length && !error && <p>{t("No station codes match the filters.")}</p>}
    </div>
  </section>
}
