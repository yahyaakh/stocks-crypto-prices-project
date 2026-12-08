// The full options page for one stock (/live/options/DUOL): every contract that traded in the latest
// session and a summary per expiry.
import { useEffect, useMemo, useState } from "react"
import { Link, useParams } from "react-router-dom"
import { Card, Metric, Text, Table, TableHead, TableHeaderCell, TableBody, TableRow, TableCell } from "@tremor/react"
import {
  CELL, CALL_COLOR, PUT_COLOR, ContractsTable, OptionsSummary, PossiblyNote, VolumeResetWarning,
  fixed2, int, isNum, price, sectionTitle, sessionHeading, shortDate,
} from "./optionsShared"

const PAGE = 50
const MIN_VOLUMES = [0, 10, 100, 1000]
const SORTS = {
  premium: ["Premium", c => c.premium],
  volume: ["Volume", c => c.volume],
  vol_oi: ["Volume ÷ open int.", c => c.oi ? c.volume / c.oi : c.volume ? Infinity : 0],
  oi_change: ["Open int. change", c => isNum(c.oi_change) ? c.oi_change : -Infinity],
  days: ["Days to expiry (soonest)", c => -c.days],
}
const control = {
  backgroundColor: "#1f2937", color: "#e5e7eb", border: "1px solid #374151", borderRadius: "6px",
  padding: "4px 8px", fontSize: "14px",
}
const labelStyle = { display: "flex", flexDirection: "column", gap: "4px", color: "#9ca3af", fontSize: "12px" }

export default function StockOptions() {
  const { symbol } = useParams()
  const [data, setData] = useState(null)
  const [error, setError] = useState("")
  const [kind, setKind] = useState("all")
  const [expiry, setExpiry] = useState("all")
  const [minVolume, setMinVolume] = useState(0)
  const [flaggedOnly, setFlaggedOnly] = useState(false)
  const [sort, setSort] = useState("premium")
  const [shown, setShown] = useState(PAGE)

  useEffect(() => {
    let cancelled = false
    setData(null)
    setError("")
    fetch(`/api/stocks/${encodeURIComponent(symbol)}/options/all/`)
      .then(async r => {
        const body = await r.json().catch(() => ({}))
        if (!r.ok) throw new Error(body.error || `HTTP ${r.status}`)
        return body
      })
      .then(d => { if (!cancelled) setData(d) })
      .catch(e => { if (!cancelled) setError(e.message || "Could not load options") })
    return () => { cancelled = true }
  }, [symbol])

  const filtered = useMemo(() => {
    if (!data?.all_contracts) return []
    const key = SORTS[sort][1]
    return data.all_contracts
      .filter(c => (kind === "all" || c.kind === kind) && (expiry === "all" || c.expiry === expiry)
        && c.volume >= minVolume && (!flaggedOnly || c.unusual || c.possibly_unusual))
      .sort((a, b) => key(b) - key(a))
  }, [data, kind, expiry, minVolume, flaggedOnly, sort])
  useEffect(() => setShown(PAGE), [kind, expiry, minVolume, flaggedOnly, sort])

  const wrap = children => <div className="p-6 max-w-6xl mx-auto">{children}</div>
  if (error) return wrap(<Card><Text>Could not load options for <strong>{symbol}</strong>: {error}</Text></Card>)
  if (!data) return wrap(<p style={{ color: "white" }}>Loading {symbol} options…</p>)
  if (!data.available) return wrap(
    <Card>
      <Text>{symbol}: {data.reason || "no options data"}.</Text>
      <Link to={`/stock/${encodeURIComponent(symbol)}`} style={{ color: "#60a5fa" }}>← Back to the overview</Link>
    </Card>
  )

  const flagged = data.unusual_count + data.possibly_unusual_count

  return wrap(
    <>
      <Card>
        <div className="flex justify-between items-start flex-wrap gap-2">
          <div>
            <Text>Options activity · {sessionHeading(data)}</Text>
            <Metric>{data.name || symbol} ({symbol}){isNum(data.spot) ? ` · ${price(data.spot)}` : ""}</Metric>
          </div>
          <Link to={`/stock/${encodeURIComponent(symbol)}`} style={{ color: "#60a5fa", fontSize: "14px" }}>← Overview</Link>
        </div>
        <VolumeResetWarning data={data} />
        <OptionsSummary totals={data.totals} />
        <Text className="mt-2" style={{ fontSize: "12px" }}>
          {int(data.all_count)} different contracts traded in {data.expiries.length} expiries.{" "}
          {data.unusual_count > 0 && `${int(data.unusual_count)} unusual (●): at least 100 traded and more than the open interest at the start of the day. `}
          {data.possibly_unusual_count > 0 && `${int(data.possibly_unusual_count)} possibly unusual (○): at least 100 traded and more than half the open interest now. `}
          {flagged === 0 && "None unusual."}
        </Text>
        {data.oi_shown === "end" && <PossiblyNote />}
      </Card>

      <Card className="mt-4">
        <Text>By expiry · click a row to filter the contracts</Text>
        <Table className="mt-2">
          <TableHead>
            <TableRow>
              <TableHeaderCell className={CELL}>Expiry</TableHeaderCell>
              <TableHeaderCell className={CELL}>Days</TableHeaderCell>
              <TableHeaderCell className={CELL}>Calls traded</TableHeaderCell>
              <TableHeaderCell className={CELL}>Puts traded</TableHeaderCell>
              <TableHeaderCell className={CELL}>Puts per call</TableHeaderCell>
              <TableHeaderCell className={CELL}>Open calls</TableHeaderCell>
              <TableHeaderCell className={CELL}>Open puts</TableHeaderCell>
              <TableHeaderCell className={CELL}>Unusual</TableHeaderCell>
            </TableRow>
          </TableHead>
          <TableBody>
            {data.expiries.map(e => (
              <TableRow key={e.expiry} onClick={() => setExpiry(e.expiry)} style={{
                cursor: "pointer", backgroundColor: e.expiry === expiry ? "rgba(59,130,246,0.3)" : undefined,
              }}>
                <TableCell className={CELL}>{shortDate(e.expiry, data.session)}</TableCell>
                <TableCell className={CELL}>{e.days}</TableCell>
                <TableCell className={CELL} style={{ color: CALL_COLOR }}>{int(e.call_volume)}</TableCell>
                <TableCell className={CELL} style={{ color: PUT_COLOR }}>{int(e.put_volume)}</TableCell>
                <TableCell className={CELL}>{fixed2(e.put_call_volume)}</TableCell>
                <TableCell className={CELL}>{int(e.call_oi)}</TableCell>
                <TableCell className={CELL}>{int(e.put_oi)}</TableCell>
                <TableCell className={CELL}>
                  {e.unusual > 0 && <span style={{ color: "#fbbf24" }}>● {e.unusual} </span>}
                  {e.possibly_unusual > 0 && <span style={{ color: "#fbbf24" }}>○ {e.possibly_unusual}</span>}
                  {!e.unusual && !e.possibly_unusual && "—"}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </Card>

      <Card className="mt-4">
        <div style={sectionTitle}>Contracts traded</div>
        <div className="mt-2 flex flex-wrap gap-4 items-end">
          <label style={labelStyle}>Type
            <select style={control} value={kind} onChange={e => setKind(e.target.value)}>
              <option value="all">Calls and puts</option><option value="C">Calls</option><option value="P">Puts</option>
            </select>
          </label>
          <label style={labelStyle}>Expiry
            <select style={control} value={expiry} onChange={e => setExpiry(e.target.value)}>
              <option value="all">All expiries</option>
              {data.expiries.map(e => <option key={e.expiry} value={e.expiry}>{shortDate(e.expiry, data.session)} ({e.days} days)</option>)}
            </select>
          </label>
          <label style={labelStyle}>Min. volume
            <select style={control} value={minVolume} onChange={e => setMinVolume(Number(e.target.value))}>
              {MIN_VOLUMES.map(v => <option key={v} value={v}>{v ? int(v) : "Any"}</option>)}
            </select>
          </label>
          <label style={labelStyle}>Sort by
            <select style={control} value={sort} onChange={e => setSort(e.target.value)}>
              {Object.entries(SORTS).map(([k, [name]]) => <option key={k} value={k}>{name}</option>)}
            </select>
          </label>
          <label style={{ ...labelStyle, flexDirection: "row", alignItems: "center", fontSize: "14px", color: "#e5e7eb" }}>
            <input type="checkbox" checked={flaggedOnly} onChange={e => setFlaggedOnly(e.target.checked)} />
            Unusual only
          </label>
        </div>
        <Text className="mt-2" style={{ fontSize: "12px" }}>
          {int(filtered.length)} {filtered.length === 1 ? "contract matches" : "contracts match"}
          {data.all_contracts.length < data.all_count ? ` (the page has the ${int(data.all_contracts.length)} largest of ${int(data.all_count)} by premium)` : ""}.
        </Text>
        {filtered.length > 0 && (
          <ContractsTable contracts={filtered.slice(0, shown)} session={data.session} oiShown={data.oi_shown} flags />
        )}
        {filtered.length > shown && (
          <button onClick={() => setShown(shown + PAGE)} style={{
            marginTop: "12px", padding: "6px 14px", borderRadius: "6px", border: "none", cursor: "pointer",
            color: "white", backgroundColor: "#374151",
          }}>Show {Math.min(PAGE, filtered.length - shown)} more</button>
        )}
      </Card>
    </>
  )
}
