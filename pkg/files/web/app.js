/* =====================================================================
 * WireGuard 控制台 — 前端逻辑（无框架、无构建、CSP 兼容）
 *
 * 约定：
 *  - 所有用户数据渲染前必须经过 esc()；
 *  - 所有写请求自动附带 X-CSRF-Token（取自 wg_csrf Cookie）；
 *  - 后端错误统一为 {ok:false, error, code}，401 + code=unauthenticated 才会
 *    弹登录闸门，避免把网络抖动误判成掉登录。
 * ===================================================================== */
(function () {
  "use strict";

  /* ------------------------------------------------------------------ */
  /* 基础工具                                                            */
  /* ------------------------------------------------------------------ */

  var $ = function (id) { return document.getElementById(id); };
  var $$ = function (sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); };

  var ESCAPES = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
  function esc(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, function (c) { return ESCAPES[c]; });
  }

  function show(el, visible) {
    if (!el) return;
    el.hidden = !visible;
  }

  function setText(id, text) {
    var el = $(id);
    if (el) el.textContent = text == null ? "" : String(text);
  }

  function apiError(message, code, status) {
    var e = new Error(message);
    e.code = code || "";
    e.status = status || 0;
    return e;
  }

  function readCookie(name) {
    var target = name + "=";
    var parts = String(document.cookie || "").split(";");
    for (var i = 0; i < parts.length; i++) {
      var part = parts[i].trim();
      if (part.indexOf(target) === 0) return decodeURIComponent(part.slice(target.length));
    }
    return "";
  }

  /* ------------------------------------------------------------------ */
  /* 全局状态                                                            */
  /* ------------------------------------------------------------------ */

  var state = {
    view: "overview",
    status: null,
    peers: [],
    auth: { enabled: false, hasPassword: false, authed: true },
    searching: "",
    filter: "all",
    batchMode: false,
    settingsDirty: false,
    busy: false,
    pollTimer: 0,
    renameId: "",
    detailPeer: null,
    detailText: "",
    confirmResolve: null
  };

  var VIEW_TITLES = {
    overview: "概览",
    peers: "客户端",
    settings: "网络设置",
    container: "容器",
    security: "安全与备份"
  };

  /* ------------------------------------------------------------------ */
  /* Toast / 弹窗 / 确认框                                                */
  /* ------------------------------------------------------------------ */

  function toast(message, kind) {
    var box = $("toastBox");
    if (!box) return;
    var el = document.createElement("div");
    el.className = "toast " + (kind || "");
    el.setAttribute("role", "status");
    var bar = document.createElement("span");
    bar.className = "bar";
    var text = document.createElement("span");
    text.className = "toast-text";
    text.textContent = String(message || "");
    el.appendChild(bar);
    el.appendChild(text);
    box.appendChild(el);
    setTimeout(function () {
      el.classList.add("out");
      setTimeout(function () { if (el.parentNode) el.parentNode.removeChild(el); }, 200);
    }, kind === "err" ? 5200 : 3000);
  }

  function openModal(id) {
    var mask = $(id);
    if (!mask) return;
    mask.hidden = false;
    var focusable = mask.querySelector("input, select, textarea, button");
    if (focusable) setTimeout(function () { focusable.focus(); }, 40);
  }

  function closeModal(mask) {
    if (!mask) return;
    mask.hidden = true;
    if (mask.id === "detailModal") {
      state.detailText = "";
      setText("cfgText", "");
      var qr = $("qrBox");
      if (qr) qr.innerHTML = "";
    }
    if (mask.id === "confirmModal" && state.confirmResolve) {
      var resolve = state.confirmResolve;
      state.confirmResolve = null;
      resolve(false);
    }
  }

  function confirmDialog(opts) {
    var mask = $("confirmModal");
    setText("confirmTitle", opts.title || "确认操作");
    setText("confirmText", opts.text || "");
    var ok = $("confirmOk");
    ok.textContent = opts.okText || "确认";
    ok.className = "btn " + (opts.danger === false ? "btn-primary" : "btn-danger");
    mask.hidden = false;
    return new Promise(function (resolve) {
      state.confirmResolve = resolve;
    });
  }

  function resolveConfirm(value) {
    var resolve = state.confirmResolve;
    state.confirmResolve = null;
    $("confirmModal").hidden = true;
    if (resolve) resolve(value);
  }

  /* ------------------------------------------------------------------ */
  /* API                                                                 */
  /* ------------------------------------------------------------------ */

  function api(path, opts) {
    opts = opts || {};
    var headers = { "Accept": "application/json" };
    var init = { method: opts.method || "GET", headers: headers, credentials: "same-origin" };
    if (opts.body !== undefined) {
      headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(opts.body);
    }
    if (init.method !== "GET" && init.method !== "HEAD") {
      var csrf = readCookie("wg_csrf");
      if (csrf) headers["X-CSRF-Token"] = csrf;
    }

    var controller = null;
    var timeout = opts.timeout || 20000;
    if (window.AbortController) {
      controller = new AbortController();
      init.signal = controller.signal;
    }
    var timer = setTimeout(function () { if (controller) controller.abort(); }, timeout);

    return fetch(path, init).then(function (res) {
      clearTimeout(timer);
      if (opts.raw) {
        if (!res.ok) throw apiError("请求失败（HTTP " + res.status + "）", "http_error", res.status);
        return res;
      }
      if (opts.text) {
        if (!res.ok) throw apiError("请求失败（HTTP " + res.status + "）", "http_error", res.status);
        return res.text();
      }
      return res.text().then(function (raw) {
        var data = null;
        if (raw) {
          try { data = JSON.parse(raw); } catch (e) { data = null; }
        }
        if (!res.ok || (data && data.ok === false)) {
          var message = (data && (data.error || data.message)) || ("请求失败（HTTP " + res.status + "）");
          var code = (data && data.code) || (res.status === 401 ? "unauthenticated" : "http_error");
          throw apiError(message, code, res.status);
        }
        return data || {};
      });
    }, function (err) {
      clearTimeout(timer);
      if (err && err.name === "AbortError") throw apiError("请求超时，请检查网络或稍后重试", "timeout", 0);
      throw apiError("无法连接管理服务，请确认应用已启动", "network", 0);
    });
  }

  function handleError(err) {
    if (err && err.code === "unauthenticated") {
      state.auth.authed = false;
      state.auth.hasPassword = true;
      showGate("login", err.message);
      return;
    }
    if (err && err.code === "not_initialized") {
      toast("服务器尚未初始化，已切换到「网络设置」：填好参数后点「完成初始化」", "warn");
      switchView("settings");
      return;
    }
    toast((err && err.message) || "操作失败", "err");
  }

  /* ------------------------------------------------------------------ */
  /* 登录闸门                                                            */
  /* ------------------------------------------------------------------ */

  function showGate(mode, message) {
    var gate = $("loginGate");
    setText("loginDesc", mode === "setup" ? "首次使用，请设置管理密码" : "输入管理密码以继续");
    var err = $("loginError");
    if (message) {
      err.textContent = message;
      err.hidden = false;
    } else {
      err.hidden = true;
    }
    $("loginPassword").value = "";
    gate.hidden = false;
    $("app").hidden = true;
    setTimeout(function () { $("loginPassword").focus(); }, 60);
  }

  function hideGate() {
    $("loginGate").hidden = true;
    $("app").hidden = false;
  }

  function submitLogin(event) {
    event.preventDefault();
    var password = $("loginPassword").value;
    if (!password) {
      $("loginError").textContent = "请输入密码";
      $("loginError").hidden = false;
      return;
    }
    var btn = $("loginSubmit");
    btn.disabled = true;
    api("api/auth/login", { method: "POST", body: { password: password } })
      .then(function () {
        state.auth.authed = true;
        state.auth.enabled = true;
        state.auth.hasPassword = true;
        hideGate();
        show($("logoutBtn"), true);
        show($("disableAuthBtn"), true);
        loadAll();
      })
      .catch(function (err) {
        $("loginError").textContent = err.message;
        $("loginError").hidden = false;
        $("loginPassword").select();
      })
      .finally(function () { btn.disabled = false; });
  }

  /* ------------------------------------------------------------------ */
  /* 视图切换                                                            */
  /* ------------------------------------------------------------------ */

  function switchView(name, persist) {
    if (!VIEW_TITLES[name]) name = "overview";
    state.view = name;
    $$(".nav-item").forEach(function (btn) {
      btn.classList.toggle("on", btn.getAttribute("data-view") === name);
    });
    $$(".view").forEach(function (section) {
      section.classList.toggle("on", section.getAttribute("data-view") === name);
    });
    setText("viewTitle", VIEW_TITLES[name]);
    document.title = VIEW_TITLES[name] + " · WireGuard 控制台";
    if (persist !== false) {
      try { sessionStorage.setItem("wg.view", name); } catch (e) { /* 忽略 */ }
    }
    closeSidebar();
    window.scrollTo(0, 0);
  }

  function closeSidebar() {
    var sidebar = $("sidebar");
    if (sidebar) sidebar.classList.remove("open");
    var menu = $("menuBtn");
    if (menu) menu.setAttribute("aria-expanded", "false");
  }

  /* ------------------------------------------------------------------ */
  /* 状态加载与渲染                                                       */
  /* ------------------------------------------------------------------ */

  function loadAll() {
    return Promise.all([loadStatus(), loadPeers()]).catch(handleError);
  }

  function loadStatus() {
    return api("api/status").then(function (data) {
      state.status = data;
      renderStatus();
      return data;
    });
  }

  function loadPeers() {
    return api("api/peers").then(function (data) {
      state.peers = (data && data.peers) || [];
      renderPeers();
      // 在线数只有 peers 到手才能算准：renderStatus 通常先于 peers 返回，
      // 这里补一次，避免概览的「在线客户端」一直停在 0 直到下一次轮询。
      setText("statOnline", String(onlineCount()));
      renderTrafficTotals();
      // 详情弹窗开着时同步累计值（可能刚被清零/有新增流量）
      if (state.detailPeer) {
        var fresh = peerById(state.detailPeer.id);
        if (fresh) {
          state.detailPeer = fresh;
          renderDetailTraffic(fresh);
        }
      }
      return state.peers;
    });
  }

  function onlineCount() {
    return state.peers.filter(function (p) { return p.online; }).length;
  }

  /* ---- 累计流量（1.1.0） ---- */

  // 与后端 fmt_bytes 保持一致的显示格式
  function fmtBytes(n) {
    var v = Number(n) || 0;
    var units = ["B", "KiB", "MiB", "GiB", "TiB", "PiB"];
    var i = 0;
    while (v >= 1024 && i < units.length - 1) { v = v / 1024; i++; }
    if (i === 0) return Math.round(v) + " B";
    return (v >= 100 ? v.toFixed(0) : v >= 10 ? v.toFixed(1) : v.toFixed(2)) + " " + units[i];
  }

  function peerTraffic(p) {
    var t = (p && p.traffic) || {};
    return { rx: Number(t.rx) || 0, tx: Number(t.tx) || 0, since: Number(t.since) || 0 };
  }

  function renderTrafficTotals() {
    var rx = 0, tx = 0;
    state.peers.forEach(function (p) {
      var t = peerTraffic(p);
      rx += t.rx;
      tx += t.tx;
    });
    setText("statTotalTraffic", "↓ " + fmtBytes(rx));
    setText("statTotalTrafficSub", "↑ " + fmtBytes(tx) + " · " + state.peers.length + " 个客户端");
  }

  function renderDetailTraffic(peer) {
    var box = $("detailTraffic");
    if (!box) return;
    if (!peer) { show(box, false); return; }
    var t = peerTraffic(peer);
    setText("detailRx", fmtBytes(t.rx));
    setText("detailTx", fmtBytes(t.tx));
    setText("detailSession", "↓" + (peer.rx || "0 B") + " ↑" + (peer.tx || "0 B"));
    var since = t.since ? new Date(t.since * 1000) : null;
    if (since) {
      setText("detailSession", "↓" + (peer.rx || "0 B") + " ↑" + (peer.tx || "0 B") +
        " · 自 " + (since.getMonth() + 1) + "/" + since.getDate() + " 统计");
    }
    box.setAttribute("data-peer", peer.id || "");
    var btn = $("resetTrafficBtn");
    if (btn) btn.setAttribute("data-peer", peer.id || "");
    show(box, true);
  }

  // 授权目录候选（0.6.1）：来自 fnOS「应用设置 → 授权目录」，后端读 TRIM_DATA_ACCESSIBLE_PATHS
  function renderAuthPaths(d) {
    var paths = (d && d.authorized_paths) || [];
    var list = $("authPathList");
    if (list && typeof document.createElement === "function") {
      list.innerHTML = "";
      paths.forEach(function (p) {
        var opt = document.createElement("option");
        opt.value = String(p).replace(/\/+$/, "") + "/wireguard";
        list.appendChild(opt);
      });
    }
    var hint = $("authPathHint");
    if (hint) {
      hint.textContent = paths.length
        ? "已授权目录：" + paths.join("、") + "；可直接选其下的 wireguard/ 子目录。"
        : "容器 /config 映射到 NAS 的目录，默认放在应用数据目录下；如需放到共享目录，请先在 fnOS「应用设置 → 授权目录」中添加（例如 /vol1/docker），再填写 /vol1/docker/wireguard。";
    }
  }

  function renderStatus() {
    var d = state.status;
    if (!d) return;
    var s = d.settings || {};
    var c = d.container || {};
    var online = !!d.interface_up;

    setText("versionText", "v" + (d.version || "-"));
    setText("modeTag", d.mock ? "模拟模式" : (d.mode === "container" ? "容器模式" : "原生模式"));

    var pill = $("statusPill");
    var pillText = $("statusText");
    if (pill && pillText) {
      var cls = d.mock ? "pill pill-warn" : (online ? "pill pill-ok" : "pill pill-err");
      pill.className = cls;
      pillText.textContent = d.mock ? "模拟运行" : (online ? "运行中" : "未运行");
    }

    var side = $("sideStatus");
    if (side) {
      side.className = "side-status " + (online || d.mock ? "ok" : "warn");
      setText("sideStatusText", online || d.mock ? "服务运行中" : "服务未运行");
    }

    // 概览统计
    setText("statState", !d.initialized ? "待初始化" : (d.mock ? "模拟" : (online ? "正常" : "停止")));
    setText("statStateSub", !d.initialized
      ? "填写参数后完成初始化"
      : (d.mock ? "未检测到 docker" : (d.mode === "container" ? "linuxserver/wireguard" : "本机接口 wg0")));
    setText("statOnline", String(onlineCount()));
    setText("statPeersSub", "共 " + (d.peer_count || 0) + " 个");
    setText("statPort", s.port || "-");
    setText("statSubnet", s.subnet || "-");
    setText("statServerIp", d.server_ip ? "服务器 " + d.server_ip : "尚未初始化");

    setText("navPeerCount", String(d.peer_count || 0));

    // 服务器卡片
    setText("serverKey", d.server_public_key || "尚未生成");
    var epText = d.client_endpoint || ((s.endpoint || "（自动探测）") + " : " + (s.port || "-"));
    setText("serverEndpoint", epText);
    var epRow = $("serverEndpoint");
    if (epRow) {
      epRow.title = d.client_endpoint_source === "manual"
        ? "使用「网络设置」里填写的地址"
        : "自动探测（可在「网络设置」里显式填写域名）";
    }
    setText("serverWan", s.wan_iface === "auto" ? (d.wan_iface || "自动") : (s.wan_iface || "-"));
    setText("serverDns", s.dns || "-");
    setText("serverMtu", (s.mtu || "-") + " / " + (s.keepalive != null ? s.keepalive : "-") + "s");
    setText("serverNat", s.nat === false ? "已关闭" : "已开启");

    // 安全横幅
    var sec = d.security || {};
    var warnings = sec.warnings || [];
    var banner = $("secBanner");
    if (banner) {
      if (warnings.length) {
        setText("secBannerText", warnings[0]);
        show(banner, true);
      } else {
        show(banner, false);
      }
    }

    // 首次使用引导（0.6.8）：未初始化时后端会拒绝「创建客户端 / 应用 / 保存设置」，
    // 必须在这里给出明确入口，否则用户只看到「请先完成服务器初始化」却找不到地方可点。
    var initialized = !!d.initialized;
    show($("initBanner"), !initialized);
    var saveBtn = $("saveSettingsBtn");
    if (saveBtn) saveBtn.textContent = initialized ? "保存设置" : "完成初始化";

    // 设置表单（避免覆盖用户正在编辑的内容）
    if (!state.settingsDirty) fillSettings(s);

    // 容器视图
    var deployed = !!(c.deployed && d.mode === "container");
    show($("deployForm"), !deployed);
    show($("deployStatus"), deployed);
    setText("deployTag", deployed ? "已部署" : "未部署");
    // Docker 自检：部署按钮上方直接显示「为什么不能部署」（0.6.3）
    var hint = $("dockerHint");
    if (hint && !hint.classList.contains("err")) {
      var dOk = c.docker_ok;
      if (!deployed && !d.mock && dOk === false) {
        hint.textContent = c.docker_detail || "Docker 不可用";
        show(hint, true);
      } else if (!deployed && !d.mock && dOk === true) {
        hint.textContent = "已就绪：" + (c.docker_detail || "Docker 可用");
        show(hint, true);
      } else {
        show(hint, false);
      }
    }
    renderAuthPaths(d);
    if (deployed) {
      setText("cName", c.name || "-");
      setText("cImage", c.image || "-");
      setText("cRunning", c.running ? "运行中" : "已停止");
      setText("cConfigDir", c.config_dir || "-");
    } else if (!$("dConfigDir").value) {
      $("dConfigDir").value = c.config_dir || d.default_config_dir || "";
    }

    // 安全视图
    setText("authTag", sec.password_set ? (sec.auth_enabled ? "已启用" : "已设置但未启用") : "未启用");
    var pwdBtn = $("passwordBtn");
    if (pwdBtn) pwdBtn.textContent = sec.password_set ? "修改密码" : "设置密码";
    show($("disableAuthBtn"), !!sec.auth_enabled);
    setText("sessionWho", sec.auth_enabled ? (state.auth.authed ? "已登录管理员" : "未登录") : "无需登录");
    setText("sessionHow", d.mock ? "模拟模式（本地）" : "fnOS 统一网关 / 本机直连");
    setText("sessionVersion", (d.version || "-") + " · " + (d.mode || "-"));
    renderChecklist(d);

    updateDirtyHint();
  }

  function renderChecklist(d) {
    var list = $("securityChecklist");
    if (!list) return;
    var sec = d.security || {};
    var items = [];
    if (sec.password_set) {
      items.push([true, "已设置管理密码（PBKDF2 加盐存储）"]);
    } else {
      items.push([false, "未设置管理密码：同网络内任何人都能打开控制台并查看全部密钥"]);
    }
    items.push([true, "所有写请求均需 CSRF 双提交校验"]);
    items.push([true, "密码哈希与会话数据保存在本机 state.json（权限 0600）"]);
    items.push([true, "配置目录限制在数据盘（/vol1…/vol5），卸载只删除本应用创建过的目录"]);
    if (d.mock) items.push([false, "当前为模拟模式，未连接真实 docker/WireGuard"]);

    list.innerHTML = items.map(function (it) {
      var mark = '<span class="mark ' + (it[0] ? "ok" : "bad") + '">' + (it[0] ? "✓" : "!") + "</span>";
      return "<li>" + mark + "<span>" + esc(it[1]) + "</span></li>";
    }).join("");
  }

  /* ------------------------------------------------------------------ */
  /* 客户端列表                                                          */
  /* ------------------------------------------------------------------ */

  function filteredPeers() {
    var q = state.searching.trim().toLowerCase();
    return state.peers.filter(function (p) {
      if (state.filter === "online" && !p.online) return false;
      if (state.filter === "offline" && (p.online || p.enabled === false)) return false;
      if (state.filter === "disabled" && p.enabled !== false) return false;
      if (!q) return true;
      return (p.name || "").toLowerCase().indexOf(q) >= 0 ||
        (p.ip || "").indexOf(q) >= 0 ||
        (p.public_key || "").toLowerCase().indexOf(q) >= 0;
    });
  }

  function routeLabel(peer) {
    var route = peer.route || {};
    if (route.mode === "split" && route.cidr) return "分流 " + route.cidr;
    return "全量";
  }

  function renderPeers() {
    var list = $("peerList");
    if (!list) return;
    var rows = filteredPeers();
    setText("peerEmptyText", state.peers.length === 0 ? "暂无客户端" : "没有匹配的客户端");
    show($("peerEmpty"), rows.length === 0);

    list.innerHTML = rows.map(function (p) {
      var disabled = p.enabled === false;
      var dot = '<span class="peer-dot' + (p.online && !disabled ? " online" : "") + '"></span>';
      var sub = esc(p.ip || "-") + " · " + esc(routeLabel(p)) + (disabled ? " · 已禁用" : "");
      var tr = peerTraffic(p);
      var trafficTitle = "本次会话（容器重启后清零）：↓" + (p.rx || "0 B") + " ↑" + (p.tx || "0 B");
      var actions = [
        '<button type="button" class="btn btn-xs" data-act="config" data-id="' + esc(p.id) + '">配置</button>',
        '<button type="button" class="btn btn-xs" data-act="toggle" data-id="' + esc(p.id) + '">' + (disabled ? "启用" : "停用") + "</button>",
        '<button type="button" class="btn btn-xs" data-act="rename" data-id="' + esc(p.id) + '">改名</button>',
        '<button type="button" class="btn btn-xs" data-act="delete" data-id="' + esc(p.id) + '">删除</button>'
      ].join("");
      return '<div class="peer-row' + (disabled ? " disabled" : "") + '" data-id="' + esc(p.id) + '">' +
        '<div class="peer-id">' + dot +
        '<span class="peer-name"><b>' + esc(p.name) + '</b><span>' + sub + "</span></span></div>" +
        '<div class="peer-meta">' +
        '<span class="peer-hs">' + esc(p.handshake || "从未连接") + "</span>" +
        '<span class="peer-traffic" title="' + esc(trafficTitle) + '">↓' +
        esc(fmtBytes(tr.rx)) + " ↑" + esc(fmtBytes(tr.tx)) + "</span>" +
        '<span class="peer-state"><span class="pill ' + (disabled ? "" : (p.online ? "pill-ok" : "")) + '"><i></i>' +
        (disabled ? "禁用" : (p.online ? "在线" : "离线")) + "</span></span>" +
        "</div>" +
        '<div class="peer-actions">' + actions + "</div>" +
        "</div>";
    }).join("");

    renderOverviewPeers();
  }

  function renderOverviewPeers() {
    var box = $("overviewPeers");
    if (!box) return;
    var recent = state.peers.slice().sort(function (a, b) {
      return (b.created_at || 0) - (a.created_at || 0);
    }).slice(0, 5);
    if (!recent.length) {
      box.innerHTML = '<p class="muted small">还没有客户端，点击「创建客户端」开始。</p>';
      return;
    }
    box.innerHTML = recent.map(function (p) {
      var dot = '<span class="peer-dot' + (p.online ? " online" : "") + '" style="width:8px;height:8px;border-radius:50%;background:' +
        (p.online ? "var(--ok)" : "var(--border-strong)") + '"></span>';
      return '<div class="mini-row">' + dot +
        '<span class="name">' + esc(p.name) + "</span>" +
        '<span class="ip">' + esc(p.ip) + "</span></div>";
    }).join("");
  }

  function peerById(id) {
    return state.peers.filter(function (p) { return p.id === id; })[0] || null;
  }

  function openCreateModal(batch) {
    state.batchMode = !!batch;
    setText("createTitle", batch ? "批量创建客户端" : "创建客户端");
    $("peerCount").value = batch ? 5 : 1;
    $("peerName").value = "";
    $("peerName").placeholder = batch ? "例如 团队（自动编号）" : "例如 手机";
    setRoute("full");
    $("routeCidr").value = "";
    $("routeSeg").dataset.mode = "full";
    openModal("createModal");
  }

  function setRoute(mode) {
    $$("#routeSeg .seg-btn").forEach(function (btn) {
      btn.classList.toggle("on", btn.getAttribute("data-route") === mode);
    });
    $("routeSeg").dataset.mode = mode;
    show($("cidrField"), mode === "split");
  }

  function createPeers() {
    var count = parseInt($("peerCount").value, 10);
    if (!count || count < 1 || count > 50) {
      toast("数量需在 1–50 之间", "err");
      return;
    }
    var routeMode = $("routeSeg").dataset.mode || "full";
    var body = { route_mode: routeMode, route_cidr: $("routeCidr").value.trim() };
    if (routeMode === "split" && !body.route_cidr) {
      toast("分流模式请填写内网网段，例如 192.168.1.0/24", "err");
      return;
    }
    var name = $("peerName").value.trim();
    var btn = $("createConfirm");
    btn.disabled = true;

    var task;
    if (state.batchMode || count > 1) {
      body.count = count;
      body.name_prefix = name;
      task = api("api/peers/batch", { method: "POST", body: body });
    } else {
      body.name = name;
      task = api("api/peers", { method: "POST", body: body });
    }

    task.then(function (res) {
      closeModal($("createModal"));
      loadPeers();
      loadStatus();
      var created = res.peers ? res.peers.length : 1;
      var msg = res.message || ("已创建 " + created + " 个客户端");
      if (res.has_failures && res.errors && res.errors.length) {
        msg += "；失败：" + res.errors.map(function (e) { return e.name + "（" + e.error + "）"; }).join("、");
        toast(msg, "warn");
      } else {
        toast(msg, "ok");
      }
      if (res.peer && !state.batchMode) openDetail(res.peer.id);
      else switchView("peers");
    }).catch(handleError).finally(function () { btn.disabled = false; });
  }

  function openDetail(id) {
    var peer = peerById(id);
    if (!peer) return;
    state.detailPeer = peer;
    setText("detailTitle", peer.name + " · " + peer.ip);
    setText("cfgText", "加载中…");
    var qr = $("qrBox");
    qr.innerHTML = "";
    renderDetailWarn();
    renderDetailTraffic(peer);
    openModal("detailModal");
    api("api/peers/" + encodeURIComponent(id) + "/config", { text: true }).then(function (text) {
      state.detailText = text;
      setText("cfgText", text);
      renderQr(text);
    }).catch(function (err) {
      setText("cfgText", "加载失败：" + err.message);
    });
  }

  function renderDetailWarn() {
    var el = $("detailWarn");
    if (!el) return;
    var d = state.status || {};
    var src = d.client_endpoint_source || "";
    var msg = "";
    if (src === "lan") {
      msg = "当前 Endpoint 是自动探测到的内网地址，客户端只能在同一内网使用；外网连接请在「网络设置」填写公网 IP 或 DDNS 域名后重新下载配置。";
    } else if (src === "placeholder") {
      msg = "未能自动探测公网地址，配置里的 Endpoint 仍是占位符，客户端无法连接；请先到「网络设置」填写公网 IP / 域名。";
    }
    el.textContent = msg;
    show(el, !!msg);
  }

  function renderQr(text) {
    var qr = $("qrBox");
    if (!qr || typeof qrcode !== "function") return;
    try {
      var code = qrcode(0, "M");
      code.addData(text);
      code.make();
      var img = document.createElement("img");
      img.alt = "客户端配置二维码";
      img.src = code.createDataURL(6, 2);
      qr.innerHTML = "";
      qr.appendChild(img);
    } catch (e) {
      qr.textContent = "二维码生成失败";
    }
  }

  function togglePeer(id) {
    api("api/peers/" + encodeURIComponent(id) + "/toggle", { method: "POST" })
      .then(function (res) { toast(res.message || "已切换状态", "ok"); return loadPeers(); })
      .then(function () { return loadStatus(); })
      .catch(handleError);
  }

  function resetPeerTraffic() {
    var peer = state.detailPeer;
    if (!peer) return;
    confirmDialog({
      title: "清零累计流量",
      text: "将把「" + peer.name + "」的累计下载/上传清零，此操作无法撤销。是否继续？",
      okText: "清零"
    }).then(function (yes) {
      if (!yes) return null;
      return api("api/peers/" + encodeURIComponent(peer.id) + "/reset-traffic", { method: "POST" })
        .then(function (res) {
          toast(res.message || "已清零累计流量", "ok");
          return loadPeers();
        });
    }).catch(handleError);
  }

  function renamePeer(id) {
    var peer = peerById(id);
    if (!peer) return;
    state.renameId = id;
    $("renameInput").value = peer.name;
    openModal("renameModal");
    setTimeout(function () { $("renameInput").select(); }, 60);
  }

  function doRename() {
    var name = $("renameInput").value.trim();
    if (!name) { toast("请输入新名称", "err"); return; }
    var btn = $("renameConfirm");
    btn.disabled = true;
    api("api/peers/" + encodeURIComponent(state.renameId), { method: "PUT", body: { name: name } })
      .then(function () {
        closeModal($("renameModal"));
        toast("已重命名", "ok");
        return loadPeers();
      })
      .catch(handleError)
      .finally(function () { btn.disabled = false; });
  }

  function deletePeer(id) {
    var peer = peerById(id);
    if (!peer) return;
    confirmDialog({
      title: "删除客户端",
      text: "确定删除「" + peer.name + "」？该客户端的配置将立即失效，无法恢复。",
      okText: "删除"
    }).then(function (ok) {
      if (!ok) return;
      api("api/peers/" + encodeURIComponent(id), { method: "DELETE" })
        .then(function (res) {
          toast(res.message || "已删除", "ok");
          loadPeers();
          loadStatus();
        })
        .catch(handleError);
    });
  }

  /* ------------------------------------------------------------------ */
  /* 设置表单                                                            */
  /* ------------------------------------------------------------------ */

  function fillSettings(s) {
    if (!s) return;
    var map = {
      fEndpoint: s.endpoint || "",
      fPort: s.port != null ? s.port : "",
      fSubnet: s.subnet || "",
      fDns: s.dns || "",
      fMtu: s.mtu != null ? s.mtu : "",
      fKeepalive: s.keepalive != null ? s.keepalive : "",
      fWanIface: s.wan_iface || "auto"
    };
    Object.keys(map).forEach(function (id) {
      var el = $(id);
      if (el && document.activeElement !== el) el.value = map[id];
    });
    $("fNat").checked = s.nat !== false;
  }

  function collectSettings() {
    return {
      endpoint: $("fEndpoint").value.trim(),
      port: $("fPort").value.trim(),
      subnet: $("fSubnet").value.trim(),
      dns: $("fDns").value.trim(),
      mtu: $("fMtu").value.trim(),
      keepalive: $("fKeepalive").value.trim(),
      wan_iface: $("fWanIface").value.trim() || "auto",
      nat: $("fNat").checked
    };
  }

  function updateDirtyHint() {
    show($("dirtyHint"), state.settingsDirty);
  }

  function isServerInitialized() {
    return !!(state.status && state.status.initialized);
  }

  function saveSettings(event) {
    if (event) event.preventDefault();
    var btn = $("saveSettingsBtn");
    var firstRun = !isServerInitialized();
    btn.disabled = true;
    var body = collectSettings();
    var req = firstRun
      ? api("api/init", { method: "POST", body: body, timeout: 60000 })
      : api("api/settings", { method: "POST", body: body, timeout: 60000 });
    req.then(function (res) {
      state.settingsDirty = false;
      updateDirtyHint();
      toast(res.message || (firstRun ? "初始化完成" : "设置已保存"), "ok");
      return loadAll().then(function () {
        if (!firstRun) return null;
        // 首次初始化后自动应用一次；失败不阻断（可到概览页点「应用到运行时」重试）
        return api("api/apply", { method: "POST", timeout: 180000 })
          .then(function (r) {
            toast(r.message || "已应用到运行时", "ok");
            return loadStatus();
          })
          .catch(function (err) {
            toast("初始化已完成，但应用到运行时失败：" + ((err && err.message) || err), "err");
          });
      });
    }).catch(handleError).finally(function () { btn.disabled = false; });
  }

  function applyRuntime() {
    var btn = $("quickApply");
    if (btn) btn.disabled = true;
    api("api/apply", { method: "POST", timeout: 60000 })
      .then(function (res) { toast(res.message || "已应用", "ok"); return loadStatus(); })
      .catch(handleError)
      .finally(function () { if (btn) btn.disabled = false; });
  }

  /* ------------------------------------------------------------------ */
  /* 部署 / 销毁                                                         */
  /* ------------------------------------------------------------------ */

  function deployContainer() {
    var body = {
      config_dir: $("dConfigDir").value.trim(),
      port: $("dPort").value.trim(),
      subnet: $("dSubnet").value.trim(),
      dns: $("dDns").value.trim(),
      mtu: $("dMtu").value.trim(),
      pull: $("dPull").checked
    };
    var btn = $("deployBtn");
    btn.disabled = true;
    btn.textContent = "部署中，请稍候…";
    var hint = $("dockerHint");
    if (hint) {
      hint.classList.remove("err");
      hint.textContent = "";
      hint.hidden = true;
    }
    api("api/container/deploy", { method: "POST", body: body, timeout: 300000 })
      .then(function () {
        toast("容器已部署", "ok");
        return loadAll();
      })
      .catch(function (err) {
        if (err && err.code === "deploy_failed") {
          var hint = $("dockerHint");
          hint.classList.add("err");
          hint.textContent = err.message;
          hint.hidden = false;
          toast("部署失败，具体原因见下方提示", "err");
          return;
        }
        handleError(err);
      })
      .finally(function () {
        btn.disabled = false;
        btn.textContent = "部署容器";
      });
  }

  function containerAction(action, confirmOpts) {
    var run = function () {
      api("api/container/" + action, { method: "POST", timeout: 120000 })
        .then(function (res) { toast(res.message || "操作完成", "ok"); return loadAll(); })
        .catch(handleError);
    };
    if (!confirmOpts) { run(); return; }
    confirmDialog(confirmOpts).then(function (ok) { if (ok) run(); });
  }

  /* ------------------------------------------------------------------ */
  /* 备份 / 导入 / 重置                                                   */
  /* ------------------------------------------------------------------ */

  function exportConfig() {
    confirmDialog({
      title: "导出配置",
      text: "导出文件包含服务器私钥和全部客户端私钥，请仅保存在可信位置。继续导出？",
      okText: "导出",
      danger: false
    }).then(function (ok) {
      if (!ok) return;
      api("api/config/export", { raw: true })
        .then(function (res) { return res.blob(); })
        .then(function (blob) {
          var url = URL.createObjectURL(blob);
          var a = document.createElement("a");
          var stamp = new Date().toISOString().slice(0, 19).replace(/[:T]/g, "-");
          a.href = url;
          a.download = "wireguard-backup-" + stamp + ".json";
          document.body.appendChild(a);
          a.click();
          document.body.removeChild(a);
          setTimeout(function () { URL.revokeObjectURL(url); }, 2000);
          toast("已导出配置文件", "ok");
        })
        .catch(handleError);
    });
  }

  function importConfig(file) {
    if (!file) return;
    if (file.size > 2 * 1024 * 1024) { toast("文件过大（上限 2MB）", "err"); return; }
    var reader = new FileReader();
    reader.onload = function () {
      var data;
      try { data = JSON.parse(String(reader.result)); } catch (e) { toast("不是合法的 JSON 文件", "err"); return; }
      confirmDialog({
        title: "导入配置",
        text: "导入会覆盖当前服务器密钥与全部客户端，且无法撤销。确定继续？",
        okText: "导入覆盖"
      }).then(function (ok) {
        if (!ok) return;
        api("api/config/import", { method: "POST", body: { data: data }, timeout: 120000 })
          .then(function (res) { toast(res.message || "导入成功", "ok"); return loadAll(); })
          .catch(handleError);
      });
    };
    reader.onerror = function () { toast("读取文件失败", "err"); };
    reader.readAsText(file);
    $("importFile").value = "";
  }

  function resetServer() {
    confirmDialog({
      title: "重置服务器",
      text: "将删除服务器密钥、全部客户端、以及运行时配置，容器本身保留。此操作不可恢复。",
      okText: "重置"
    }).then(function (ok) {
      if (!ok) return;
      api("api/reset", { method: "POST", timeout: 120000 })
        .then(function (res) { toast(res.message || "已重置", "ok"); return loadAll(); })
        .catch(handleError);
    });
  }

  function destroyAll() {
    confirmDialog({
      title: "卸载并删除全部数据",
      text: "将停止并删除容器，同时删除由本应用创建的配置目录（含全部客户端密钥）。此操作不可恢复！",
      okText: "全部删除"
    }).then(function (ok) {
      if (!ok) return;
      api("api/container/destroy", { method: "POST", timeout: 180000 })
        .then(function (res) {
          toast(res.message || "已删除", "ok");
          state.settingsDirty = false;
          return loadAll();
        })
        .catch(handleError);
    });
  }

  /* ------------------------------------------------------------------ */
  /* 密码认证                                                            */
  /* ------------------------------------------------------------------ */

  function openPasswordModal() {
    var sec = (state.status && state.status.security) || {};
    var needOld = !!(sec.password_set && sec.auth_enabled);
    setText("pwdTitle", sec.password_set ? "修改管理密码" : "设置管理密码");
    setText("pwdNewLabel", sec.password_set ? "新密码" : "密码");
    show($("pwdOldField"), needOld);
    $("pwdOld").value = "";
    $("pwdNew").value = "";
    $("pwdConfirm").value = "";
    $("pwdError").hidden = true;
    openModal("passwordModal");
  }

  function submitPassword() {
    var needOld = !$("pwdOldField").hidden;
    var oldPassword = $("pwdOld").value;
    var password = $("pwdNew").value;
    var confirm = $("pwdConfirm").value;
    var errBox = $("pwdError");

    function fail(msg) { errBox.textContent = msg; errBox.hidden = false; }

    if (needOld && !oldPassword) { fail("请输入当前密码"); return; }
    if (!password) { fail("请输入密码"); return; }
    if (password.length < 8) { fail("密码长度至少 8 位"); return; }
    if (password !== confirm) { fail("两次输入的密码不一致"); return; }

    var body = { password: password };
    if (needOld) body.old_password = oldPassword;

    var btn = $("pwdConfirmBtn");
    btn.disabled = true;
    api("api/auth/setup", { method: "POST", body: body })
      .then(function (res) {
        closeModal($("passwordModal"));
        toast(res.message || "密码已保存", "ok");
        state.auth.hasPassword = true;
        state.auth.enabled = true;
        state.auth.authed = true;
        return loadAll();
      })
      .catch(function (err) { fail(err.message); })
      .finally(function () { btn.disabled = false; });
  }

  function disableAuth() {
    confirmDialog({
      title: "关闭密码认证",
      text: "关闭后，任何能打开该页面的人都可以管理 VPN 并查看全部密钥。确定关闭？",
      okText: "关闭认证"
    }).then(function (ok) {
      if (!ok) return;
      api("api/auth/disable", { method: "POST" })
        .then(function () { toast("密码认证已关闭", "ok"); return loadAll(); })
        .catch(handleError);
    });
  }

  function logout() {
    if (!state.auth.hasPassword) {
      toast("当前未启用密码认证，无需退出", "warn");
      return;
    }
    api("api/auth/logout", { method: "POST" })
      .catch(function () { /* 已失效也继续本地登出 */ })
      .finally(function () {
        state.auth.authed = false;
        state.status = null;
        state.peers = [];
        $("app").hidden = true;
        showGate("login", "");
      });
  }

  /* ------------------------------------------------------------------ */
  /* 事件绑定                                                            */
  /* ------------------------------------------------------------------ */

  function bind() {
    // 登录
    $("loginForm").addEventListener("submit", submitLogin);

    // 导航
    $$(".nav-item").forEach(function (btn) {
      btn.addEventListener("click", function () { switchView(btn.getAttribute("data-view")); });
    });
    $("menuBtn").addEventListener("click", function () {
      var sidebar = $("sidebar");
      var open = !sidebar.classList.contains("open");
      sidebar.classList.toggle("open", open);
      $("menuBtn").setAttribute("aria-expanded", open ? "true" : "false");
    });
    $("refreshBtn").addEventListener("click", function () {
      loadAll().then(function () { toast("数据已刷新", "ok"); }).catch(handleError);
    });
    $("logoutBtn").addEventListener("click", logout);
    $("logoutBtn2").addEventListener("click", logout);
    $("gotoPeers").addEventListener("click", function () { switchView("peers"); });

    // 概览快捷操作
    $("quickAdd").addEventListener("click", function () { openCreateModal(false); });
    $("quickApply").addEventListener("click", applyRuntime);
    $("quickExport").addEventListener("click", exportConfig);
    $("copyKeyBtn").addEventListener("click", function () {
      var key = (state.status && state.status.server_public_key) || "";
      copyText(key, "公钥已复制");
    });
    $("secBannerBtn").addEventListener("click", function () { switchView("security"); });
    $("initBannerBtn").addEventListener("click", function () {
      switchView("settings");
      var ep = $("fEndpoint");
      if (ep) { ep.focus(); ep.select(); }
      toast("填写连接地址后点「完成初始化」；域名可留空，会自动使用 NAS 的出口 IP", "warn");
    });

    // 客户端列表
    $("peerSearch").addEventListener("input", function (e) {
      state.searching = e.target.value;
      renderPeers();
    });
    $("peerFilter").addEventListener("change", function (e) {
      state.filter = e.target.value;
      renderPeers();
    });
    $("peerList").addEventListener("click", function (e) {
      var btn = e.target.closest("[data-act]");
      if (!btn) return;
      var id = btn.getAttribute("data-id");
      var act = btn.getAttribute("data-act");
      if (act === "config") openDetail(id);
      else if (act === "toggle") togglePeer(id);
      else if (act === "rename") renamePeer(id);
      else if (act === "delete") deletePeer(id);
    });

    $("addPeerBtn").addEventListener("click", function () { openCreateModal(false); });
    $("batchBtn").addEventListener("click", function () { openCreateModal(true); });
    $("createConfirm").addEventListener("click", createPeers);
    $$("#routeSeg .seg-btn").forEach(function (btn) {
      btn.addEventListener("click", function () { setRoute(btn.getAttribute("data-route")); });
    });

    // 详情弹窗
    $("copyCfgBtn").addEventListener("click", function () {
      copyText(state.detailText || "", "配置已复制");
    });
    $("downloadBtn").addEventListener("click", function () {
      if (!state.detailPeer) return;
      var a = document.createElement("a");
      a.href = "api/peers/" + encodeURIComponent(state.detailPeer.id) + "/config";
      a.download = "wg-" + state.detailPeer.name.replace(/[^\w\-]+/g, "_") + ".conf";
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
    });
    var resetTrafficBtn = $("resetTrafficBtn");
    if (resetTrafficBtn) {
      resetTrafficBtn.addEventListener("click", resetPeerTraffic);
    }

    // 重命名
    $("renameConfirm").addEventListener("click", doRename);
    $("renameInput").addEventListener("keydown", function (e) {
      if (e.key === "Enter" && !e.isComposing) doRename();
    });

    // 设置
    $("settingsForm").addEventListener("submit", saveSettings);
    $("settingsForm").addEventListener("input", function () {
      state.settingsDirty = true;
      updateDirtyHint();
    });
    $("settingsForm").addEventListener("change", function () {
      state.settingsDirty = true;
      updateDirtyHint();
    });
    $("exportBtn").addEventListener("click", exportConfig);
    $("importBtn").addEventListener("click", function () { $("importFile").click(); });
    $("importFile").addEventListener("change", function (e) { importConfig(e.target.files[0]); });
    $("resetBtn").addEventListener("click", resetServer);
    $("destroyBtn").addEventListener("click", destroyAll);

    // 容器
    $("deployBtn").addEventListener("click", deployContainer);
    $("restartBtn").addEventListener("click", function () {
      containerAction("restart", { title: "重启容器", text: "重启会断开当前所有在线客户端，确定继续？", okText: "重启", danger: false });
    });
    $("removeBtn").addEventListener("click", function () {
      containerAction("remove", { title: "移除容器", text: "容器将被删除，映射目录中的配置会保留。确定继续？", okText: "移除" });
    });
    $("destroyContainerBtn").addEventListener("click", destroyAll);

    // 安全
    $("passwordBtn").addEventListener("click", openPasswordModal);
    $("pwdConfirmBtn").addEventListener("click", submitPassword);
    $("disableAuthBtn").addEventListener("click", disableAuth);

    // 通用弹窗关闭
    $$("[data-close]").forEach(function (el) {
      el.addEventListener("click", function () {
        var mask = el.closest(".modal-mask");
        if (mask) closeModal(mask);
      });
    });
    $$(".modal-mask").forEach(function (mask) {
      mask.addEventListener("mousedown", function (e) {
        if (e.target === mask) closeModal(mask);
      });
    });
    $("confirmOk").addEventListener("click", function () { resolveConfirm(true); });
    $("confirmCancel").addEventListener("click", function () { resolveConfirm(false); });

    document.addEventListener("keydown", function (e) {
      if (e.key !== "Escape") return;
      if (!$("confirmModal").hidden) { resolveConfirm(false); return; }
      var open = $$(".modal-mask").filter(function (m) { return !m.hidden; }).pop();
      if (open) closeModal(open);
      else closeSidebar();
    });

    // 密码弹窗回车提交
    ["pwdOld", "pwdNew", "pwdConfirm"].forEach(function (id) {
      $(id).addEventListener("keydown", function (e) {
        if (e.key === "Enter" && !e.isComposing) submitPassword();
      });
    });

    window.addEventListener("beforeunload", function (e) {
      if (state.settingsDirty) {
        e.preventDefault();
        e.returnValue = "";
      }
    });

    document.addEventListener("visibilitychange", function () {
      if (document.visibilityState === "visible") pollTick(true);
    });
  }

  function copyText(text, okMessage) {
    if (!text) { toast("没有可复制的内容", "err"); return; }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text)
        .then(function () { toast(okMessage || "已复制", "ok"); })
        .catch(function () { fallbackCopy(text, okMessage); });
      return;
    }
    fallbackCopy(text, okMessage);
  }

  function fallbackCopy(text, okMessage) {
    var area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    var ok = false;
    try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
    document.body.removeChild(area);
    toast(ok ? (okMessage || "已复制") : "复制失败，请手动选择文本", ok ? "ok" : "err");
  }

  /* ------------------------------------------------------------------ */
  /* 轮询                                                                */
  /* ------------------------------------------------------------------ */

  function pollTick(force) {
    if (document.visibilityState !== "visible") return;
    if (state.view !== "overview" && state.view !== "peers") return;
    if (!state.auth.authed && state.auth.enabled) return;
    if (!$("detailModal").hidden) return;
    var run = force || !state.busy;
    if (!run) return;
    state.busy = true;
    loadStatus().catch(function () { /* 静默 */ }).then(function () {
      return loadPeers().catch(function () { /* 静默 */ });
    }).then(function () { state.busy = false; }, function () { state.busy = false; });
  }

  /* ------------------------------------------------------------------ */
  /* 启动                                                                */
  /* ------------------------------------------------------------------ */

  function boot() {
    bind();

    var savedView = "";
    try { savedView = sessionStorage.getItem("wg.view") || ""; } catch (e) { savedView = ""; }
    if (savedView && VIEW_TITLES[savedView]) switchView(savedView, false);

    api("api/auth/status").then(function (data) {
      state.auth.enabled = !!data.auth_enabled;
      state.auth.hasPassword = !!data.has_password;
      state.auth.authed = !!data.authed;

      if (data.has_password && !data.authed) {
        showGate("login", "");
        return;
      }
      hideGate();
      show($("logoutBtn"), !!data.auth_enabled);
      show($("disableAuthBtn"), !!data.auth_enabled);
      return loadAll().then(function () {
        // 首次使用：直接落到「网络设置」，否则用户只会在创建客户端时看到「请先完成服务器初始化」
        if (!isServerInitialized()) {
          switchView("settings", false);
          toast("服务器尚未初始化：填好连接地址与网段后点「完成初始化」", "warn");
        }
      });
    }).catch(function (err) {
      hideGate();
      toast("读取认证状态失败：" + err.message, "err");
      loadAll();
    });

    state.pollTimer = setInterval(function () { pollTick(false); }, 15000);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
