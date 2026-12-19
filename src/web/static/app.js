/*
 * 手机只读镜像页前端逻辑(无框架单文件; 由 src/web/server.py 以 /static/app.js 提供)。
 *
 * 数据流: EventSource(/api/stream) → apply(message) 更新快照/状态条/名单 → renderRoster();
 *         画面帧按 frame_rev 走 /frame.jpg 加载, 同一时刻只保留一个在途请求。
 * 交互: 单指拖动 / 双指捏合 / 滚轮缩放 / 地图工具菜单 / 全屏与横屏回退。
 * 注意: 本文件会被 PyInstaller 打进包内, 改完必须重新打包; public_smoke 会检查
 *       fittedImageSize、lockLandscape 等字符串; 文案 key 必须与 src/web/copy.py 一致。
 */
"use strict";
(() => {
  // ---- 区块：文案与全局状态 ----
  const $ = id => document.getElementById(id);
  const labels = JSON.parse($("mirror-copy").textContent);
  // 用函数式替换: 玩家名/文案里出现 $& 之类时不会被当作替换模式解析。
  const label = (key, value) => value === undefined ? labels[key] : labels[key].replace("{0}", () => String(value));
  let image = $("map");
  const stage = $("stage");
  let source, snapshot = {}, newest = 0, loading = false, pending = 0, connected = false, generation = 0;
  let lastMessage = 0, lastFrame = 0, lastScene = null, frameTimer, scale = 1, pan = {x: 0, y: 0};
  let rosterSignature = "", hideLeftOverride = null, highlightOverride = null;
  const expandedPlayers = new Set(), collapsedGroups = new Set();
  const pointers = new Map();
  let frameSize = {width: 0, height: 0};
  // ---- 区块：缩放与平移 ----
  function fittedImageSize() {
    // ratio 取 max 即"等比例铺满"(cover), 多出的部分靠拖动查看。
    const width = stage.clientWidth, height = stage.clientHeight;
    const sourceWidth = frameSize.width || snapshot.frame_width || width || 1;
    const sourceHeight = frameSize.height || snapshot.frame_height || height || 1;
    const ratio = Math.max(width / sourceWidth, height / sourceHeight);
    return {width: sourceWidth * ratio, height: sourceHeight * ratio};
  }
  function stagePoint(event) {
    // 横屏回退时页面被 CSS 旋转了 90°, 指针坐标要按旋转后的轴换算。
    const rect = stage.getBoundingClientRect();
    return document.body.classList.contains("landscape-fallback")
      ? {x: event.clientY - rect.top, y: rect.right - event.clientX}
      : {x: event.clientX - rect.left, y: event.clientY - rect.top};
  }
  function transform() {
    // 把 pan 夹在边界内: 图小于视口时 max 为 0, 避免把图拖出屏幕。
    const fitted = fittedImageSize();
    const maxX = Math.max(0, (fitted.width * scale - stage.clientWidth) / 2);
    const maxY = Math.max(0, (fitted.height * scale - stage.clientHeight) / 2);
    pan.x = Math.max(-maxX, Math.min(maxX, pan.x));
    pan.y = Math.max(-maxY, Math.min(maxY, pan.y));
    image.style.width = `${fitted.width}px`;
    image.style.height = `${fitted.height}px`;
    image.style.transform = `translate(-50%,-50%) translate(${pan.x}px,${pan.y}px) scale(${scale})`;
  }
  function reset() { scale = 1; pan = {x: 0, y: 0}; transform(); }
  function zoom(factor, point) {
    // 以手指/鼠标位置为锚点缩放: 保持锚点下的图像位置不动, 只改变比例。
    const old = scale;
    scale = Math.max(1, Math.min(6, scale * factor));
    const x = point ? point.x - stage.clientWidth / 2 : 0;
    const y = point ? point.y - stage.clientHeight / 2 : 0;
    pan = {x: x - (x - pan.x) * scale / old, y: y - (y - pan.y) * scale / old};
    transform();
  }
  function geometry() {
    const values = [...pointers.values()];
    if (values.length < 2) return {point: values[0], distance: 0};
    return {point: {x: (values[0].x + values[1].x) / 2, y: (values[0].y + values[1].y) / 2},
            distance: Math.hypot(values[0].x - values[1].x, values[0].y - values[1].y)};
  }
  stage.addEventListener("pointerdown", event => {
    // 用 Pointer Events 统一鼠标/触摸; 多指时只取前两指参与缩放计算。
    stage.setPointerCapture(event.pointerId);
    pointers.set(event.pointerId, stagePoint(event));
  });
  stage.addEventListener("pointermove", event => {
    if (!pointers.has(event.pointerId)) return;
    const before = geometry();
    pointers.set(event.pointerId, stagePoint(event));
    const after = geometry();
    // 双指距离比即缩放倍率; 中点位移叠加到 pan 上完成拖拽。
    if (before.distance && after.distance) zoom(after.distance / before.distance, before.point);
    pan.x += after.point.x - before.point.x; pan.y += after.point.y - before.point.y;
    transform();
  });
  for (const name of ["pointerup", "pointercancel", "lostpointercapture"]) {
    stage.addEventListener(name, event => pointers.delete(event.pointerId));
  }
  // passive:false 才能 preventDefault, 阻止滚轮缩放时页面跟着滚动。
  stage.addEventListener("wheel", event => { event.preventDefault(); zoom(event.deltaY < 0 ? 1.15 : 1 / 1.15, stagePoint(event)); }, {passive:false});
  // ---- 区块：地图工具菜单与铺满 ----
  $("zoom-in").onclick = () => zoom(1.3);
  $("zoom-out").onclick = () => zoom(1 / 1.3);
  $("reset").onclick = reset;
  const mapTools = $("map-tools");
  document.addEventListener("click", event => { if (!mapTools.contains(event.target)) mapTools.open = false; });
  document.addEventListener("keydown", event => { if (event.key === "Escape") mapTools.open = false; });
  $("focus").onclick = () => {
    document.body.classList.toggle("focus-map");
    $("focus").textContent = label(document.body.classList.contains("focus-map") ? "leaveFocus" : "focus");
    mapTools.open = false;
    transform();
  };
  // ---- 区块：全屏与横屏 ----
  const fullscreenButton = $("fullscreen");
  // 从主屏幕启动(PWA/iOS)时没有 Fullscreen API, 用"横屏"状态代替真正全屏。
  const standalone = window.matchMedia("(display-mode: standalone)").matches || Boolean(navigator.standalone);
  let standaloneLandscape = standalone, fullscreenActive = false, fullscreenBusy = false, orientationEpoch = 0, toastTimer;
  const fullscreenElement = () => document.fullscreenElement || document.webkitFullscreenElement;
  function fullscreenNotice(text) {
    $("fullscreen-notice").textContent = text;
    $("fullscreen-notice").hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { $("fullscreen-notice").hidden = true; }, 8000);
  }
  function layout() {
    // 手机全屏且竖屏时退化为 CSS 旋转 90° 的横屏布局, 兼容不能锁定方向的浏览器。
    const portrait = window.innerHeight > window.innerWidth;
    const mobile = window.matchMedia("(pointer: coarse)").matches || window.innerWidth <= 820;
    document.body.classList.toggle("landscape-fallback", fullscreenActive && portrait && mobile);
    pointers.clear();
    requestAnimationFrame(transform);
  }
  async function lockLandscape() {
    // epoch 防止连续切换时, 先发起的 await 返回后又把最新布局状态覆盖掉。
    const epoch = ++orientationEpoch;
    try {
      if (screen.orientation?.lock) await screen.orientation.lock("landscape");
    } catch (_) { /* 不支持系统锁定时，由横屏页面布局接管。 */ }
    if (epoch === orientationEpoch) layout();
  }
  function syncFullscreen() {
    const native = Boolean(fullscreenElement());
    const active = native || standaloneLandscape;
    document.body.classList.toggle("fullscreen-app", active);
    // 按钮文案随三种状态切换: 原生全屏 / 主屏横屏 / 普通浏览器。
    fullscreenButton.textContent = label(native ? "exitFullscreen" : standalone ? (active ? "exitLandscape" : "landscape") : "fullscreen");
    fullscreenButton.setAttribute("aria-pressed", String(active));
    if (active !== fullscreenActive) {
      fullscreenActive = active;
      if (active) void lockLandscape();
      else {
        orientationEpoch += 1;
        try { screen.orientation?.unlock?.(); } catch (_) { /* 部分浏览器没有方向控制权限。 */ }
      }
    }
    layout();
  }
  fullscreenButton.onclick = async () => {
    if (fullscreenBusy) return;
    // standalone 下没有原生全屏: 直接切换横屏回退状态。
    if (standalone && !fullscreenElement()) { standaloneLandscape = !standaloneLandscape; syncFullscreen(); return; }
    fullscreenBusy = true;
    try {
      if (fullscreenElement()) {
        const exit = document.exitFullscreen || document.webkitExitFullscreen;
        if (exit) await exit.call(document);
      } else {
        const root = document.documentElement;
        const request = root.requestFullscreen || root.webkitRequestFullscreen;
        if (!request) {
          fullscreenNotice(label("fullscreenUnavailable"));
          return;
        }
        await request.call(root, {navigationUI: "hide"});
      }
      syncFullscreen();
    } catch (_) {
      fullscreenNotice(label("fullscreenRejected"));
    } finally { fullscreenBusy = false; }
  };
  document.addEventListener("fullscreenchange", syncFullscreen);
  document.addEventListener("webkitfullscreenchange", syncFullscreen);
  window.addEventListener("resize", layout);
  screen.orientation?.addEventListener?.("change", layout);
  syncFullscreen();
  // ---- 区块：名单渲染 ----
  const rank = {alive: 0, killed: 1, unknown: 2, left: 3};
  const compareNames = (a, b) => {
    const first = a.name.toLocaleLowerCase(), second = b.name.toLocaleLowerCase();
    return first < second ? -1 : first > second ? 1 : 0;
  };
  function text(tag, className, value) {
    const element = document.createElement(tag); element.className = className; element.textContent = value;
    return element;
  }
  // 单元格复用表 + 滚动动画表: 2Hz 重渲染时不重建同名玩家, 避免动画每次重启。
  const rosterCells = new Map(), scrollAnimations = new WeakMap();
  const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
  const scrollObserver = new ResizeObserver(entries => {
    for (const {target} of entries) {
      updateScrollingText(target.classList.contains("scroll-text") ? target.parentElement : target);
    }
  });
  function updateScrollingText(cell) {
    // 只有文本超出单元格宽度才滚动; 系统开启"减少动画"时直接省略。
    const content = cell.firstElementChild;
    const distance = !reducedMotion.matches && cell.clientWidth > 0
      ? Math.max(0, content.offsetWidth - cell.clientWidth) : 0;
    const current = scrollAnimations.get(cell);
    if (current?.distance === distance) return;
    current?.animation.cancel();
    scrollAnimations.delete(cell);
    if (!distance) return;
    const travel = distance / 52 * 1000, duration = travel + 2000;
    const start = "translateX(0px)", end = `translateX(${-distance}px)`;
    const animation = content.animate([
      {transform: start, offset: 0},
      {transform: start, offset: 1000 / duration},
      {transform: end, offset: (1000 + travel) / duration},
      {transform: end, offset: 1},
    ], {duration, iterations: Infinity});
    scrollAnimations.set(cell, {distance, animation});
  }
  reducedMotion.addEventListener("change", () => {
    for (const {name, vehicle} of rosterCells.values()) {
      updateScrollingText(name);
      updateScrollingText(vehicle);
    }
  });
  function releaseTextCell(cell) {
    if (!cell) return;
    scrollObserver.unobserve(cell);
    scrollObserver.unobserve(cell.firstElementChild);
    scrollAnimations.get(cell)?.animation.cancel();
    scrollAnimations.delete(cell);
  }
  function scrollingCell(tag, className, value, previous) {
    // 文本没变就复用原单元格: 重建会打断跑马灯动画, 名单看起来会闪。
    if (previous?.textContent === value) return previous;
    releaseTextCell(previous);
    const cell = text(tag, className, "");
    cell.append(text("span", "scroll-text", value));
    cell.title = value;
    scrollObserver.observe(cell);
    scrollObserver.observe(cell.firstElementChild);
    return cell;
  }
  function playerItem(row, highlight) {
    // 用 details/summary 实现可展开行: 点开看本局载具明细。
    const item = document.createElement("details");
    item.className = `player ${row.status_key || "unknown"}`;
    item.open = expandedPlayers.has(row.name);
    item.addEventListener("toggle", () => { if (item.open) expandedPlayers.add(row.name); else expandedPlayers.delete(row.name); });
    if (row.is_me) item.classList.add("self");
    if (highlight && !row.is_me && row.killed_me) item.classList.add("killed-me");
    const summary = document.createElement("summary");
    const previous = rosterCells.get(row.name);
    const name = scrollingCell("strong", "player-name", row.name, previous?.name);
    const vehicle = scrollingCell("span", "vehicle", row.vehicle || "?", previous?.vehicle);
    rosterCells.set(row.name, {name, vehicle});
    const status = row.status || label("unknownStatus"), seconds = Number(row.status_time) || 0;
    const timestamp = seconds ? ` ${String(Math.floor(seconds / 60)).padStart(2, "0")}:${String(Math.floor(seconds % 60)).padStart(2, "0")}` : "";
    summary.title = `${row.name} · ${status}${timestamp}${row.killed_me ? ` · ${label("killedMe", row.killed_me)}` : ""}`;
    const statusCell = text("span", "status", status);
    if (timestamp) statusCell.append(" ", text("span", "status-time", timestamp.trim()));
    summary.append(name, vehicle, text("span", "kills", row.kills || 0), statusCell);
    const history = document.createElement("div"); history.className = "player-history";
    history.append(text("div", "history-line", `${row.name} · ${status}${timestamp}`));
    for (const entry of row.vehicles || []) {
      const line = document.createElement("div"); line.className = "history-line";
      line.append(text("span", "", entry.vehicle), text("span", "", label("killCount", entry.kills || 0))); history.append(line);
    }
    item.append(summary, history); return item;
  }
  function renderRoster() {
    const root = $("roster"), needle = $("search").value.trim().toLocaleLowerCase();
    const options = snapshot.roster_options || {};
    // 本地勾选优先于服务端偏好, 刷新页面后回落到 PC 端配置。
    const hideLeft = hideLeftOverride ?? Boolean(options.hide_left);
    const highlight = highlightOverride ?? Boolean(options.highlight_killers);
    $("hide-left").checked = hideLeft;
    $("highlight-killers").checked = highlight;
    const signature = JSON.stringify([snapshot.roster, options, hideLeft, highlight, needle]);
    // 签名不变就跳过重建: 2Hz 快照下能省掉大部分 DOM 操作。
    if (signature === rosterSignature) return;
    rosterSignature = signature;
    const scrollTop = root.scrollTop;
    root.replaceChildren();
    let total = 0, shown = 0, hiddenLeft = 0;
    for (const side of ["enemy", "friend", "unknown"]) {
      const all = side === "friend" ? [...(snapshot.roster?.friend || []), ...(snapshot.roster?.me || [])] : snapshot.roster?.[side] || [];
      // 排序: 存活优先, 再按击杀降序, 最后按昵称(本地化小写比较)。
      all.sort((a, b) => (rank[a.status_key] ?? 2) - (rank[b.status_key] ?? 2) || b.kills - a.kills || compareNames(a, b));
      total += all.length;
      hiddenLeft += all.filter(row => hideLeft && row.status_key === "left").length;
      const rows = all.filter(row => (!hideLeft || row.status_key !== "left") &&
        `${row.name} ${row.vehicle} ${row.search_text || ""}`.toLocaleLowerCase().includes(needle));
      if (!rows.length) continue;
      shown += rows.length;
      const group = document.createElement("details"); group.className = `group ${side}`;
      group.open = !collapsedGroups.has(side);
      group.addEventListener("toggle", () => { if (group.open) collapsedGroups.delete(side); else collapsedGroups.add(side); });
      group.append(text("summary", "", `${label(side)} (${rows.length})`));
      if (side === "unknown") {
        const statuses = ["alive", "killed", "left", "unknown"].filter(key => rows.some(row => row.status_key === key));
        for (const status of statuses) {
          const members = rows.filter(row => row.status_key === status).sort(compareNames);
          if (statuses.length > 1) group.append(text("div", "status-heading", `${members[0].status} (${members.length})`));
          for (const row of members) group.append(playerItem(row, highlight));
        }
      } else {
        for (const row of rows) group.append(playerItem(row, highlight));
      }
      root.append(group);
    }
    $("count").textContent = label("playerCount", needle || hiddenLeft ? `${shown}/${total}` : total);
    if (hiddenLeft) root.append(text("p", "hidden-count", label("hiddenCount", hiddenLeft)));
    if (!shown) root.append(text("p", "no-results", label(needle ? "noMatch" : total && hiddenLeft === total ? "everyoneLeft" : "waitingRoster")));
    for (const [key, {name, vehicle}] of rosterCells) {
      if (root.contains(name)) continue;
      releaseTextCell(name);
      releaseTextCell(vehicle);
      rosterCells.delete(key);
    }
    root.scrollTop = scrollTop;
  }
  $("search").addEventListener("input", renderRoster);
  $("hide-left").addEventListener("change", event => { hideLeftOverride = event.target.checked; renderRoster(); });
  $("highlight-killers").addEventListener("change", event => { highlightOverride = event.target.checked; renderRoster(); });
  // ---- 区块：连接状态与画面帧 ----
  function connection(ok) {
    connected = ok;
    $("connection").textContent = label(ok ? "connected" : "reconnecting");
    $("connection").className = `badge ${ok ? "connected" : "disconnected"}`;
    document.body.classList.toggle("disconnected-map", !ok);
    if (!ok) $("frame-status").textContent = label("disconnected");
  }
  function loadFrame(revision) {
    if (revision <= newest) return;
    // pending 合并 2Hz 的高频帧, loading 保证同一时刻只有一个在途请求。
    pending = Math.max(pending, revision);
    if (loading) return;
    loading = true;
    const requested = pending, currentGeneration = generation, next = new Image();
    const failed = () => {
      if (currentGeneration !== generation) return;
      clearTimeout(frameTimer);
      loading = false;
      next.onload = next.onerror = null;
      next.src = "";
      $("frame-status").textContent = label("retrying");
    };
    frameTimer = setTimeout(failed, 5000);
    next.onload = () => {
      if (currentGeneration !== generation) return;
      clearTimeout(frameTimer);
      lastFrame = Date.now();
      next.onload = next.onerror = null;
      // 迟到的旧请求可能比已显示的帧还老, 只有更新的才允许替换画面。
      if (requested > newest) {
        newest = requested;
        frameSize = {width: next.naturalWidth, height: next.naturalHeight};
        next.id = image.id;
        next.alt = image.alt;
        next.draggable = false;
        image.replaceWith(next);
        image = next;
        $("empty").hidden = true;
        transform();
      }
      loading = false;
      if (pending > requested) loadFrame(pending);
    };
    next.onerror = failed;
    next.src = `/frame.jpg?v=${requested}`;
  }
  // ---- 区块：SSE 消息处理与重连 ----
  function apply(message) {
    lastMessage = Date.now(); connection(true);
    if (message.kind === "snapshot" || message.kind === "frame") {
      snapshot = message;
      document.body.classList.toggle("stale-map", Boolean(snapshot.stale));
      // 只有换场景才复位缩放/平移, 同一场景的 2Hz 更新保留用户视角。
      if (lastScene !== snapshot.scene) { lastScene = snapshot.scene; reset(); }
      const sceneLabel = snapshot.scene_label || snapshot.scene || label("map");
      $("scene").textContent = sceneLabel;
      $("scene").title = sceneLabel;
      $("mode").hidden = !snapshot.planning;
      $("frame-status").textContent = label(lastFrame && Date.now() - lastFrame > 5000 ? "delayed" : snapshot.planning ? "planning" : snapshot.stale ? "cached" : "live");
      renderRoster();
      if (snapshot.frame_rev) loadFrame(snapshot.frame_rev);
    } else if (message.kind === "reset") { snapshot.roster = {}; snapshot.banner = ""; expandedPlayers.clear(); renderRoster(); }
    else if (message.kind === "threat") { snapshot.banner = message.banner; snapshot.banner_at = message.banner_at; }
    // 威胁横幅超过 10 秒自动隐藏, 避免旧警报一直挂在页面上。
    $("threat").textContent = snapshot.banner || "";
    $("threat").hidden = !snapshot.banner || Date.now() / 1000 - (snapshot.banner_at || 0) > 10;
  }
  function connect() {
    if (source) source.close();
    // 服务重开时帧编号会从零开始；新快照必须能替换旧画面。
    generation += 1; newest = 0; pending = 0; loading = false;
    clearTimeout(frameTimer);
    source = new EventSource("/api/stream");
    source.onmessage = event => { try { apply(JSON.parse(event.data)); } catch (error) { console.warn("Invalid mirror message", error); } };
    source.onerror = () => { connection(false); clearTimeout(frameTimer); generation += 1; newest = 0; pending = 0; loading = false; };
  }
  // 隐藏页面时主动断开 SSE, 回前台再重连: 省电, 也避免后台堆积事件。
  document.addEventListener("visibilitychange", () => {
    pointers.clear();
    if (document.hidden) source?.close(); else connect();
  });
  // 每秒兜底: 长时间收不到消息判定掉线, 并补拉尚未完成的新帧。
  setInterval(() => {
    if (connected && Date.now() - lastMessage > 5000) connection(false);
    if (!document.hidden && connected && pending > newest && !loading) loadFrame(pending);
    if (connected && lastFrame && Date.now() - lastFrame > 5000) $("frame-status").textContent = label("delayedHold");
    if (snapshot.banner && Date.now() / 1000 - (snapshot.banner_at || 0) > 10) $("threat").hidden = true;
  }, 1000);
  connect();
})();
