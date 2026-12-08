// Pieces shared by the options card on the stock overview and the full options page.
import { Text, Table, TableHead, TableHeaderCell, TableBody, TableRow, TableCell } from "@tremor/react"

// Tighter than Tremor's default cell padding, so eight columns fit without scrolling.
export const CELL = "px-2"
export const CALL_COLOR = "#10b981"
export const PUT_COLOR = "#ef4444"
const POSITION_STYLES = {
  opening: ["new positions", "#3b82f6"], closing: ["closing", "#f59e0b"], mixed: ["mixed", "#6b7280"],
}
export const isNum = v => typeof v === "number" && Number.isFinite(v)
export const int = v => isNum(v) ? v.toLocaleString("en-US") : "—"
export const fixed2 = v => isNum(v) ? v.toFixed(2) : "—"
export const shortMoney = v => {
  if (!isNum(v)) return "—"
  for (const [n, s] of [[1e9, "B"], [1e6, "M"], [1e3, "k"]]) if (v >= n) return "$" + (v / n).toFixed(n === 1e3 ? 0 : 1) + s
  return "$" + v.toFixed(0)
}
// "2026-12-11" -> "11 Dec" (or "15 Jan 27" in another year than the session)
export const shortDate = (iso, sessionIso) => {
  const d = new Date(iso + "T00:00:00Z")
  const sameYear = sessionIso && iso.slice(0, 4) === sessionIso.slice(0, 4)
  return d.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: sameYear ? undefined : "2-digit", timeZone: "UTC" })
}
export const weekday = iso => new Date(iso + "T00:00:00Z").toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short", timeZone: "UTC" })
export const price = v => isNum(v) ? "$" + v.toFixed(2) : "—"
export const sessionHeading = data => data.in_progress ? "so far today" : weekday(data.session)
export const tooltipStyle = { backgroundColor: "#1f2937", border: "1px solid #374151", borderRadius: "8px", color: "white" }
export const sectionTitle = { color: "#e5e7eb", fontSize: "14px", fontWeight: 600 }

// Calls and puts traded, put/call ratios, premium, and a calls-vs-puts bar.
export function OptionsSummary({ totals: t }) {
  const traded = t.call_volume + t.put_volume
  return (
    <>
      <div className="mt-3" style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(160px, 1fr))", gap: "14px 24px" }}>
        {[
          ["Calls traded", int(t.call_volume), CALL_COLOR],
          ["Puts traded", int(t.put_volume), PUT_COLOR],
          ["Puts per call (today)", fixed2(t.put_call_volume)],
          ["Puts per call (open)", fixed2(t.put_call_oi)],
          ["Call premium (approx.)", shortMoney(t.call_premium)],
          ["Put premium (approx.)", shortMoney(t.put_premium)],
        ].map(([name, value, color]) => (
          <div key={name}>
            <div style={{ color: "#9ca3af", fontSize: "12px" }}>{name}</div>
            <div style={{ color: color || "#f3f4f6", fontSize: "18px", fontWeight: 600, fontVariantNumeric: "tabular-nums" }}>{value}</div>
          </div>
        ))}
      </div>
      {traded > 0 && (
        <div className="mt-3 flex w-full rounded-full overflow-hidden" style={{ height: "10px" }} title="Calls vs puts traded">
          <div style={{ width: `${(100 * t.call_volume) / traded}%`, backgroundColor: CALL_COLOR }} />
          <div style={{ width: `${(100 * t.put_volume) / traded}%`, backgroundColor: PUT_COLOR }} />
        </div>
      )}
    </>
  )
}

export const oiHeader = oiShown => oiShown === "end" ? "Open int. now" : "Open int. at start"

// Shown when Yahoo has started quoting the new day before the open (see options.py, volume_reset).
export function VolumeResetWarning({ data }) {
  if (!data.volume_reset) return null
  return (
    <div className="mt-3" style={{ padding: "8px 12px", borderRadius: "6px", border: "1px solid #f59e0b", color: "#fde68a", fontSize: "14px" }}>
      Yahoo has started quoting today's options before the open, and its volumes no longer match {weekday(data.session)}'s
      trading. The volumes below are incomplete until the market opens at 09:30 New York time.
    </div>
  )
}

export function PossiblyNote() {
  return (
    <Text style={{ fontSize: "12px" }}>
      The open interest from before this session wasn't saved, so these contracts may or may not have started
      the day with fewer open than traded. The open interest shown already includes the session's trades.
    </Text>
  )
}

function Flag({ c }) {
  if (c.unusual) return <span title="Traded at least 100 times and more than the open interest at the start of the day" style={{ color: "#fbbf24", marginLeft: "6px" }}>●</span>
  if (c.possibly_unusual) return <span title="Possibly unusual: the open interest from before the session isn't known" style={{ color: "#fbbf24", marginLeft: "6px" }}>○</span>
  return null
}

export function ContractsTable({ contracts, session, oiShown, flags = false }) {
  return (
    <Table className="mt-1">
      <TableHead>
        <TableRow>
          <TableHeaderCell className={CELL}>Contract</TableHeaderCell>
          <TableHeaderCell className={CELL}>Days</TableHeaderCell>
          <TableHeaderCell className={CELL}>Strike vs price</TableHeaderCell>
          <TableHeaderCell className={CELL}>Volume</TableHeaderCell>
          <TableHeaderCell className={CELL}>{oiHeader(oiShown)}</TableHeaderCell>
          <TableHeaderCell className={CELL}>Premium</TableHeaderCell>
          <TableHeaderCell className={CELL}>IV</TableHeaderCell>
          <TableHeaderCell className={CELL}>Open int. change</TableHeaderCell>
        </TableRow>
      </TableHead>
      <TableBody>
        {contracts.map(c => {
          const pos = POSITION_STYLES[c.positions]
          return (
            <TableRow key={c.contract}>
              <TableCell className={CELL}>
                <span style={{ color: c.kind === "C" ? CALL_COLOR : PUT_COLOR, fontWeight: 600, whiteSpace: "nowrap" }}>
                  {shortDate(c.expiry, session)} ${c.strike} {c.kind === "C" ? "Call" : "Put"}
                </span>
                {flags && <Flag c={c} />}
              </TableCell>
              <TableCell className={CELL}>{c.days}</TableCell>
              <TableCell className={CELL}>
                {isNum(c.moneyness_pct) ? (c.moneyness_pct > 0 ? "+" : "") + c.moneyness_pct.toFixed(1) + "%" : "—"}
                <span style={{ color: "#9ca3af", fontSize: "12px", marginLeft: "6px" }}>{c.otm == null ? "" : c.otm ? "OTM" : "ITM"}</span>
              </TableCell>
              <TableCell className={CELL}>{int(c.volume)}</TableCell>
              <TableCell className={CELL}>{int(c.oi)}</TableCell>
              <TableCell className={CELL}>{shortMoney(c.premium)}</TableCell>
              <TableCell className={CELL}>{isNum(c.iv) ? c.iv.toFixed(0) + "%" : "—"}</TableCell>
              <TableCell className={CELL}>
                {isNum(c.oi_change) ? (c.oi_change > 0 ? "+" : "") + int(c.oi_change) : "—"}
                {pos && (
                  <span style={{ marginLeft: "6px", padding: "1px 8px", borderRadius: "999px", fontSize: "11px", fontWeight: 700, color: "white", backgroundColor: pos[1] }}>{pos[0]}</span>
                )}
              </TableCell>
            </TableRow>
          )
        })}
      </TableBody>
    </Table>
  )
}
