// Paper trading config form + tick actions. Extracted from App.jsx to
// keep it under the 1000-line file cap; all state stays in App.
export default function PaperConfigForm({
  paperConfig,
  setPaperConfig,
  savePaperConfig,
  configSaving,
  configMsg,
  runPaperTick,
  paperBusy,
  resetPaper,
}) {
  if (!paperConfig) return null;
  return (
    <div className="paper-config">
      <div className="pos-form-title">Config</div>
      <div className="pos-form-row">
        <label>Risk mode
          <select
            className="risk-select"
            value={paperConfig.risk_mode || "normal"}
            onChange={e => {
              // Mode change adopts the mode's recommended caps
              // (percent form) unless the user then edits them.
              const presets = {
                conservative: { max_position_pct: 20, stop_loss_pct: 10 },
                normal: { max_position_pct: 50, stop_loss_pct: 20 },
                aggressive: { max_position_pct: 80, stop_loss_pct: 50 },
              };
              setPaperConfig({
                ...paperConfig,
                risk_mode: e.target.value,
                ...presets[e.target.value],
              });
            }}
          >
            <option value="conservative">🛡 Conservative</option>
            <option value="normal">⚖ Normal</option>
            <option value="aggressive">🚀 Aggressive</option>
          </select>
        </label>
        <label>Capital
          <input type="number" value={paperConfig.initial_capital}
            onChange={e => setPaperConfig({ ...paperConfig, initial_capital: parseFloat(e.target.value) })} />
        </label>
        <label>Check every (min)
          <input type="number" value={paperConfig.check_interval_min}
            onChange={e => setPaperConfig({ ...paperConfig, check_interval_min: parseInt(e.target.value) })} />
        </label>
        <label>Max position % <em>(20 = 20%)</em>
          <input type="number" step="0.01" value={paperConfig.max_position_pct}
            onChange={e => setPaperConfig({ ...paperConfig, max_position_pct: parseFloat(e.target.value) })} />
        </label>
        <label>Stop loss % <em>(8 = 8%)</em>
          <input type="number" step="0.01" value={paperConfig.stop_loss_pct}
            onChange={e => setPaperConfig({ ...paperConfig, stop_loss_pct: parseFloat(e.target.value) })} />
        </label>
        <label className="checkbox-label">
          <input type="checkbox" checked={paperConfig.t_plus_1}
            onChange={e => setPaperConfig({ ...paperConfig, t_plus_1: e.target.checked })} />
          T+1
        </label>
        <label className="checkbox-label">
          <input type="checkbox" checked={paperConfig.trading_hours_only}
            onChange={e => setPaperConfig({ ...paperConfig, trading_hours_only: e.target.checked })} />
          Trading hours only
        </label>
        <label className="checkbox-label">
          <input type="checkbox" checked={!!paperConfig.require_approval}
            onChange={e => setPaperConfig({ ...paperConfig, require_approval: e.target.checked })} />
          Require my approval
        </label>
      </div>
      <div className="pos-form-row">
        <label className="symbols-label">Symbols (comma separated — empty = real portfolio universe)
          <input
            type="text"
            placeholder="AAPL, 600519.SS, 0700.HK"
            value={(paperConfig.enabled_symbols || []).join(", ")}
            onChange={e => setPaperConfig({
              ...paperConfig,
              enabled_symbols: e.target.value.split(",")
                .map(s => s.trim().toUpperCase()).filter(Boolean),
            })}
          />
        </label>
      </div>
      <div className="paper-actions">
        <button className="form-save" onClick={savePaperConfig} disabled={configSaving}>
          {configSaving ? "Saving..." : "Save Config"}
        </button>
        {configMsg && (
          <span className={`config-msg ${configMsg.startsWith("✓") ? "ok" : "err"}`}>
            {configMsg}
          </span>
        )}
        <button className="briefing-btn" onClick={runPaperTick} disabled={paperBusy}>
          {paperBusy ? "Running..." : "▶ Run Tick"}
        </button>
        <button className="form-cancel" onClick={resetPaper}>Reset</button>
      </div>
    </div>
  );
}
