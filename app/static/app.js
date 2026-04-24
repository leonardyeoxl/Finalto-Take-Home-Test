// Risk dashboard front-end.
//
// Connects to /ws, receives an `init` message (config + buffered P&L history)
// followed by `snapshot` messages at SNAPSHOT_HZ. Updates four Plotly charts:
//   1. P&L time series (extendTraces — O(1) per snapshot)
//   2. Positions table (re-render — handful of rows)
//   3. P&L attribution by instrument (Plotly.react with new data)
//   4. Client yield bar chart (Plotly.react)
//
// Auto-reconnects with exponential back-off on disconnect.

(() => {
  // Layouts must NOT share nested xaxis/yaxis objects across charts —
  // Plotly mutates them in place (e.g. setting type:"date" from a time-axis
  // chart), and the mutation leaks into other charts that share the
  // reference. Each chart gets a fresh layout via this builder.
  const AXIS = () => ({ gridcolor: "#2a323d", linecolor: "#2a323d", zeroline: false });
  const baseLayout = (overrides = {}) => ({
    paper_bgcolor: "rgba(0,0,0,0)",
    plot_bgcolor: "rgba(0,0,0,0)",
    font: { color: "#d8dee9", size: 11 },
    margin: { l: 60, r: 16, t: 8, b: 36 },
    legend: { orientation: "h", y: 1.12, x: 0, font: { size: 10 } },
    xaxis: AXIS(),
    yaxis: AXIS(),
    ...overrides,
  });
  const PLOT_CONFIG = { displayModeBar: false, responsive: true };

  const fmt = (x, dp = 2) => {
    if (x === null || x === undefined || Number.isNaN(x)) return "—";
    return Number(x).toLocaleString(undefined, {
      minimumFractionDigits: dp,
      maximumFractionDigits: dp,
    });
  };
  const signClass = (x) => (x > 0 ? "num-pos" : x < 0 ? "num-neg" : "num-zero");

  // ---- chart 1: P&L time series ----
  let maxHistoryPoints = 600 * 5; // overwritten by init message
  const pnlChartEl = document.getElementById("pnl-chart");
  const pnlData = [
    { x: [], y: [], name: "Total P&L", mode: "lines", line: { color: "#58a6ff", width: 2 } },
    { x: [], y: [], name: "Monetization", mode: "lines", line: { color: "#4caf50", width: 1.5 } },
    { x: [], y: [], name: "Inventory", mode: "lines", line: { color: "#ef5350", width: 1.5 } },
  ];
  Plotly.newPlot(pnlChartEl, pnlData, baseLayout({
    hovermode: "x unified",
    xaxis: { ...AXIS(), type: "date" },
    yaxis: { ...AXIS(), tickformat: ",.2f" },
  }), PLOT_CONFIG);

  function pushPnlPoints(points) {
    if (!points.length) return;
    const xs = points.map((p) => new Date(p.ts * 1000));
    const upd = {
      x: [xs, xs, xs],
      y: [points.map((p) => p.pnl), points.map((p) => p.monetization), points.map((p) => p.inventory)],
    };
    Plotly.extendTraces(pnlChartEl, upd, [0, 1, 2], maxHistoryPoints);
  }

  // ---- chart 2: positions table ----
  const posBody = document.getElementById("positions-body");
  const posRowCache = new Map();   // symbol -> tr
  function renderPositions(instruments) {
    for (const inst of instruments) {
      let tr = posRowCache.get(inst.symbol);
      if (!tr) {
        tr = document.createElement("tr");
        for (let i = 0; i < 8; i++) tr.appendChild(document.createElement("td"));
        posBody.appendChild(tr);
        posRowCache.set(inst.symbol, tr);
      }
      const cells = tr.children;
      cells[0].textContent = inst.symbol;
      cells[0].className = "pos-cell";
      cells[1].textContent = fmt(inst.mid, 5);
      cells[2].textContent = fmt(inst.position, 0);
      cells[2].className = signClass(inst.position);
      cells[3].textContent = inst.position ? fmt(inst.avg_price, 5) : "—";
      cells[4].textContent = fmt(inst.unrealized);
      cells[4].className = signClass(inst.unrealized);
      cells[5].textContent = fmt(inst.realized);
      cells[5].className = signClass(inst.realized);
      cells[6].textContent = fmt(inst.monetization);
      cells[6].className = signClass(inst.monetization);
      cells[7].textContent = fmt(inst.total);
      cells[7].className = signClass(inst.total) + " num-bold";
    }
  }

  // ---- chart 3: attribution stacked bar by instrument ----
  // x = instrument symbol (categorical), y = P&L component value (numeric)
  const attrEl = document.getElementById("attribution-chart");
  const attrLayout = () => baseLayout({
    barmode: "relative",
    xaxis: { ...AXIS(), type: "category" },
    yaxis: { ...AXIS(), tickformat: ",.2f" },
  });
  Plotly.newPlot(attrEl, [
    { x: [], y: [], name: "Monetization", type: "bar", marker: { color: "#4caf50" } },
    { x: [], y: [], name: "Realized inv.", type: "bar", marker: { color: "#58a6ff" } },
    { x: [], y: [], name: "Unrealized inv.", type: "bar", marker: { color: "#ef5350" } },
  ], attrLayout(), PLOT_CONFIG);

  function renderAttribution(instruments) {
    const x = instruments.map((i) => i.symbol);
    Plotly.react(attrEl, [
      { x, y: instruments.map((i) => i.monetization), name: "Monetization", type: "bar", marker: { color: "#4caf50" } },
      { x, y: instruments.map((i) => i.realized),     name: "Realized inv.", type: "bar", marker: { color: "#58a6ff" } },
      { x, y: instruments.map((i) => i.unrealized),   name: "Unrealized inv.", type: "bar", marker: { color: "#ef5350" } },
    ], attrLayout(), PLOT_CONFIG);
  }

  // ---- chart 4: client yield bars (horizontal) ----
  // x = numeric value, y = client name (categorical)
  const clientsEl = document.getElementById("clients-chart");
  const clientsLayout = () => baseLayout({
    barmode: "group",
    margin: { l: 90, r: 16, t: 8, b: 36 },
    xaxis: { ...AXIS(), tickformat: ",.2f" },
    yaxis: { ...AXIS(), type: "category", automargin: true },
  });
  Plotly.newPlot(clientsEl, [
    { x: [], y: [], name: "Yield", type: "bar", orientation: "h", marker: { color: "#58a6ff" } },
    { x: [], y: [], name: "Monetization", type: "bar", orientation: "h", marker: { color: "#4caf50" } },
  ], clientsLayout(), PLOT_CONFIG);

  function renderClients(clients) {
    // Sort by yield ascending so the largest contributor sits at the TOP
    // of the horizontal bar chart (Plotly draws y[0] at the bottom).
    const sorted = [...clients].sort((a, b) => a.yield - b.yield);
    const names = sorted.map((c) => c.name);
    Plotly.react(clientsEl, [
      { x: sorted.map((c) => c.yield), y: names, name: "Yield",
        type: "bar", orientation: "h", marker: { color: "#58a6ff" },
        hovertemplate: "%{y}<br>yield: %{x:,.2f}<extra></extra>" },
      { x: sorted.map((c) => c.monetization), y: names, name: "Monetization",
        type: "bar", orientation: "h", marker: { color: "#4caf50" },
        hovertemplate: "%{y}<br>monet: %{x:,.2f}<extra></extra>" },
    ], clientsLayout(), PLOT_CONFIG);
  }

  // ---- header totals ----
  const tPnl = document.getElementById("t-pnl");
  const tMonet = document.getElementById("t-monet");
  const tInv = document.getElementById("t-inv");
  function renderTotals(t) {
    tPnl.textContent = fmt(t.pnl);
    tPnl.className = "val " + signClass(t.pnl);
    tMonet.textContent = fmt(t.monetization);
    tMonet.className = "val " + signClass(t.monetization);
    tInv.textContent = fmt(t.inventory);
    tInv.className = "val " + signClass(t.inventory);
  }

  // ---- WS plumbing with reconnect ----
  const statusDot = document.getElementById("status-dot");
  const statusText = document.getElementById("status-text");
  function setStatus(live, text) {
    statusDot.classList.toggle("live", live);
    statusText.textContent = text;
  }

  let ws = null;
  let reconnectMs = 500;
  // Decimate snapshot rendering: even at 50Hz the dashboard stays smooth, but
  // there is no point re-painting bar/donut charts faster than the eye can see.
  let lastFullRenderTs = 0;
  const FULL_RENDER_INTERVAL_MS = 200;   // ≤ 5Hz for table + bars

  function handleMessage(evt) {
    let msg;
    try { msg = JSON.parse(evt.data); } catch { return; }
    if (msg.type === "init") {
      maxHistoryPoints = Math.max(60, Math.round(msg.config.pnl_history_seconds * msg.config.snapshot_hz));
      if (msg.history && msg.history.length) pushPnlPoints(msg.history);
      return;
    }
    if (msg.type === "snapshot") {
      const snap = msg.data;
      pushPnlPoints([snap.pnl_point]);
      const now = performance.now();
      if (now - lastFullRenderTs >= FULL_RENDER_INTERVAL_MS) {
        lastFullRenderTs = now;
        renderTotals(snap.totals);
        renderPositions(snap.instruments);
        renderAttribution(snap.instruments);
        renderClients(snap.clients);
      }
    }
  }

  function connect() {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const url = `${proto}//${location.host}/ws`;
    setStatus(false, "connecting…");
    ws = new WebSocket(url);
    ws.onopen = () => { setStatus(true, "live"); reconnectMs = 500; };
    ws.onmessage = handleMessage;
    ws.onerror = () => setStatus(false, "error");
    ws.onclose = () => {
      setStatus(false, `reconnecting in ${Math.round(reconnectMs / 1000)}s…`);
      setTimeout(connect, reconnectMs);
      reconnectMs = Math.min(reconnectMs * 2, 8000);
    };
  }
  connect();
})();
