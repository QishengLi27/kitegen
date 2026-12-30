import { useState, useEffect, useCallback } from "react";

const PAPER = "/paper";

// Human-in-the-loop panel: agent-proposed trades waiting for a person.
// Polls /paper/pending; renders nothing when no decision set is waiting.
export default function PaperApprovals({ onResolved }) {
  const [pending, setPending] = useState(null);
  const [pendingId, setPendingId] = useState(null);
  const [checked, setChecked] = useState({});
  const [busy, setBusy] = useState(false);

  const refresh = useCallback(() => {
    fetch(`${PAPER}/pending`)
      .then(r => r.json())
      .then(d => {
        setPending(d.pending);
        // Default: everything approved, the human unchecks what they reject.
        // Seed ONLY for a new pending id -- reseeding on every poll would
        // wipe a selection the user is still making.
        if (d.pending && d.pending.id !== pendingId) {
          setPendingId(d.pending.id);
          const all = {};
          d.pending.decisions.forEach((_, i) => { all[i] = true; });
          setChecked(all);
        } else if (!d.pending) {
          setPendingId(null);
        }
      })
      .catch(() => { /* backend not running yet */ });
  }, [pendingId]);

  useEffect(() => {
    refresh();
    const timer = setInterval(refresh, 15000);
    return () => clearInterval(timer);
  }, [refresh]);

  if (!pending) return null;

  const approve = async () => {
    const indices = pending.decisions.map((_, i) => i).filter(i => checked[i]);
    setBusy(true);
    try {
      const r = await fetch(`${PAPER}/approve`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ decisions: indices }),
      });
      const summary = await r.json();
      setPending(null);
      onResolved?.(summary);
    } catch { /* ignore */ }
    setBusy(false);
  };

  const reject = async () => {
    setBusy(true);
    try {
      await fetch(`${PAPER}/reject`, { method: "POST" });
      setPending(null);
      onResolved?.(null);
    } catch { /* ignore */ }
    setBusy(false);
  };

  return (
    <div className="paper-result">
      <div className="pos-form-title">⏸ Awaiting your approval ({pending.created_at?.slice(5, 16)})</div>
      <div className="paper-table">
        <div className="paper-row paper-row-head">
          <span></span><span>Action</span><span>Symbol</span>
          <span className="num">Shares</span><span>Reason</span>
        </div>
        {pending.decisions.map((d, i) => (
          <div key={i} className="paper-row">
            <span>
              <input
                type="checkbox"
                checked={!!checked[i]}
                onChange={e => setChecked({ ...checked, [i]: e.target.checked })}
              />
            </span>
            <span className={d.action === "buy" ? "pos-up" : "pos-down"}>{d.action}</span>
            <span className="pos-symbol">{d.symbol}</span>
            <span className="num">{d.shares}</span>
            <span className="dim">{d.reason}</span>
          </div>
        ))}
      </div>
      <div className="paper-actions">
        <button className="form-save" onClick={approve} disabled={busy}>
          {busy ? "Working..." : "✓ Approve selected"}
        </button>
        <button className="form-cancel" onClick={reject} disabled={busy}>
          ✗ Reject all
        </button>
      </div>
    </div>
  );
}
