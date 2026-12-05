// The Streaming page (web.py's streaming_page). The settings are this
// vault's own (GET /streaming/data, POST /streaming/settings: streaming.py);
// the phones and their previews too (GET /cameras/data). Which camera the
// stream shows is the recording node's, asked for and changed through the
// vault (POST /nodes/<id>/rpc), as on the Cameras page.
(function () {
  var $ = function (id) { return document.getElementById(id); };
  var PREFIX = "takeloom-camera:";
  var node = null, labels = {}, program = "", nodeCameras = [];
  var settings = null, presets = [], maxInsets = 8, instruments = [];
  var boxes = [], selected = -1, background = null, dirty = false;
  // While a stream's going, this page asks for little: the preview about
  // once a second, the cameras' pictures only every SLOW_MS.
  var streaming = false, SLOW_MS = 15000, lastPictures = 0;

  function esc(t) { return String(t == null ? "" : t).replace(/&/g, "&amp;").replace(/</g, "&lt;"); }
  function status(text, bad) { var s = $("st-status"); s.textContent = text || ""; s.style.color = bad ? "#d33" : ""; }
  function rpc(op, args) {
    if (!node) return Promise.reject(new Error("No recording node is connected."));
    return fetch("/nodes/" + node + "/rpc", {method: "POST", headers: {"Content-Type": "application/json"},
                                              body: JSON.stringify({op: op, args: args || {}})})
      .then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || r.statusText); return j; }); });
  }
  function changed() { dirty = true; status("Not saved yet."); }
  function pct(v) { return Math.round(v * 1000) / 10; }
  function clamp(v, lo, hi) { return Math.max(lo, Math.min(hi, v)); }

  // --- settings ---

  function loadSettings() {
    fetch("/streaming/data").then(function (r) { return r.json(); }).then(function (j) {
      settings = j.settings; presets = j.presets || []; maxInsets = j.max_insets || 8;
      instruments = j.instruments || [];
      $("st-key").value = settings.youtube_stream_key || "";
      $("st-targets").value = (settings.extra_targets || []).join("\n");
      var q = $("st-quality");
      q.innerHTML = "";
      var matched = false;
      presets.forEach(function (p, i) {
        var o = document.createElement("option");
        o.value = i; o.textContent = p[0];
        if (p[1] === settings.video_width && p[2] === settings.bitrate_kbps) { o.selected = true; matched = true; }
        q.appendChild(o);
      });
      if (!matched) {
        var o = document.createElement("option");
        o.value = "custom"; o.selected = true;
        o.textContent = (settings.video_width ? settings.video_width + " wide" : "Source resolution") + " (" + settings.bitrate_kbps + " kbps)";
        q.appendChild(o);
      }
      $("st-title").value = settings.title_template || "";
      $("st-desc").value = settings.description_template || "";
      var v = $("st-vis");
      v.innerHTML = "";
      (j.visibility || []).forEach(function (name) {
        var o = document.createElement("option"); o.value = name; o.textContent = name[0].toUpperCase() + name.slice(1);
        if (name === settings.visibility) o.selected = true;
        v.appendChild(o);
      });
      $("st-footer").checked = settings.footer !== false;
      $("st-dry").checked = !!settings.dry_run;
      $("st-auto").checked = settings.auto_switch !== false;
      $("st-sw-min").value = settings.switch_min_s != null ? settings.switch_min_s : 8;
      $("st-sw-max").value = settings.switch_max_s != null ? settings.switch_max_s : 20;
      $("st-fade").value = settings.transition_s != null ? settings.transition_s : 0.8;
      $("st-license").value = settings.license || "youtube";
      $("st-credit-s").value = settings.credits_seconds != null ? settings.credits_seconds : 10;
      $("st-insets-on").checked = settings.insets_enabled !== false;
      $("st-border").checked = settings.inset_border !== false;
      $("st-account").innerHTML = j.youtube_connected
        ? "YouTube account: <b>connected</b>, so each stream gets its own broadcast with this title."
        : "<span style='color:#c98a00'>No YouTube account connected</span>: the stream still goes out, under whatever "
          + "title YouTube last had for this key. Connect one in takeloom (video-ui › Settings › Streaming › Connect YouTube Account).";
      var u = $("st-unsaved");
      u.style.display = j.configured ? "none" : "";
      u.textContent = j.configured ? "" : "These settings haven't been saved here yet: the recording node streams with its own "
        + "until they are (and sends them here as its next session opens).";
      var ni = $("st-noinsets");
      ni.style.display = j.insets_available ? "none" : "";
      ni.textContent = j.insets_available ? "" : "This vault can't draw insets yet (Pillow isn't installed in its environment).";
      boxes = (settings.insets || []).map(function (b) { return {x: b.x, y: b.y, w: b.w, h: b.h, instrument: b.instrument || ""}; });
      dirty = false;
      renderBoxes();
    }).catch(function (e) { status("Couldn't load the settings: " + e.message, true); });
  }

  function gather() {
    var q = $("st-quality").value, width = settings.video_width, kbps = settings.bitrate_kbps;
    if (q !== "custom" && presets[q]) { width = presets[q][1]; kbps = presets[q][2]; }
    return {
      youtube_stream_key: $("st-key").value.trim(),
      extra_targets: $("st-targets").value.split("\n").map(function (t) { return t.trim(); }).filter(Boolean),
      video_width: width, bitrate_kbps: kbps,
      title_template: $("st-title").value, description_template: $("st-desc").value, visibility: $("st-vis").value,
      license: $("st-license").value, auto_switch: $("st-auto").checked,
      switch_min_s: +$("st-sw-min").value || 8, switch_max_s: +$("st-sw-max").value || 20,
      transition_s: +$("st-fade").value || 0, footer: $("st-footer").checked, dry_run: $("st-dry").checked, credits_seconds: +$("st-credit-s").value || 0, insets_enabled: $("st-insets-on").checked, inset_border: $("st-border").checked,
      insets: boxes.map(function (b) { return {x: b.x, y: b.y, w: b.w, h: b.h, instrument: b.instrument}; })
    };
  }

  function save() {
    status("Saving…");
    fetch("/streaming/settings", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(gather())})
      .then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || r.statusText); return j; }); })
      .then(function (j) {
        settings = j.settings; dirty = false;
        $("st-unsaved").style.display = "none";
        status("Saved. A session opening from now on streams with these.");
      }, function (e) { status(e.message, true); });
  }

  // --- the inset boxes ---

  function renderBoxes() {
    var canvas = $("st-canvas");
    canvas.innerHTML = "";
    canvas.style.backgroundImage = background ? "url('/cameras/" + encodeURIComponent(background) + "/preview.jpg?" + Date.now() + "')" : "";
    boxes.forEach(function (b, i) {
      var d = document.createElement("div");
      d.className = "box" + (i === selected ? " sel" : "");
      d.style.left = pct(b.x) + "%"; d.style.top = pct(b.y) + "%";
      d.style.width = pct(b.w) + "%"; d.style.height = pct(b.h) + "%";
      d.textContent = (i + 1) + " · " + (b.instrument || "any take");
      var grip = document.createElement("div");
      grip.className = "grip";
      d.appendChild(grip);
      d.addEventListener("pointerdown", function (ev) { startDrag(ev, i, ev.target === grip ? "size" : "move"); });
      canvas.appendChild(d);
    });
    var tb = $("st-boxes");
    tb.innerHTML = "";
    boxes.forEach(function (b, i) {
      var tr = document.createElement("tr");
      if (i === selected) tr.style.background = "#4a7dff22";
      var sel = "<select data-i='" + i + "'><option value=''>Any take</option>" + instruments.concat(
        b.instrument && instruments.indexOf(b.instrument) < 0 ? [b.instrument] : []).map(function (name) {
        return "<option" + (name === b.instrument ? " selected" : "") + ">" + esc(name) + "</option>";
      }).join("") + "</select>";
      tr.innerHTML = "<td>" + (i + 1) + "</td><td>" + sel + "</td><td class='num'>" + pct(b.x) + "%</td><td class='num'>" + pct(b.y) +
        "%</td><td class='num'>" + pct(b.w) + "%</td><td class='num'>" + pct(b.h) + "%</td><td><button data-rm='" + i + "'>Remove</button></td>";
      tb.appendChild(tr);
    });
    if (!boxes.length) tb.innerHTML = "<tr><td colspan='7' class='muted'>No insets: the stream shows the camera alone.</td></tr>";
    $("st-add").disabled = boxes.length >= maxInsets;
  }

  var drag = null;
  function startDrag(ev, i, mode) {
    ev.preventDefault();
    selected = i;
    var r = $("st-canvas").getBoundingClientRect(), b = boxes[i];
    drag = {i: i, mode: mode, x0: ev.clientX, y0: ev.clientY, w: r.width, h: r.height, b: {x: b.x, y: b.y, w: b.w, h: b.h}};
    renderBoxes();
  }
  document.addEventListener("pointermove", function (ev) {
    if (!drag) return;
    var dx = (ev.clientX - drag.x0) / drag.w, dy = (ev.clientY - drag.y0) / drag.h, b = boxes[drag.i], o = drag.b;
    var snap = function (v) { return Math.round(v * 200) / 200; };  // 0.5% steps
    if (drag.mode === "move") {
      b.x = snap(clamp(o.x + dx, 0, 1 - o.w)); b.y = snap(clamp(o.y + dy, 0, 1 - o.h));
    } else {
      b.w = snap(clamp(o.w + dx, 0.05, 1 - o.x)); b.h = snap(clamp(o.h + dy, 0.05, 1 - o.y));
      if (ev.shiftKey) b.h = snap(clamp(b.w, 0.05, 1 - o.y));  // shift: the picture's own 16:9
    }
    var el = $("st-canvas").children[drag.i];
    el.style.left = pct(b.x) + "%"; el.style.top = pct(b.y) + "%"; el.style.width = pct(b.w) + "%"; el.style.height = pct(b.h) + "%";
  });
  document.addEventListener("pointerup", function () {
    if (!drag) return;
    drag = null;
    changed();
    renderBoxes();
  });

  function layout(kind) {
    var n = Math.max(boxes.length, kind === "corners" ? 4 : 3), keep = boxes.map(function (b) { return b.instrument; });
    var w = 0.24, h = 0.24, m = 0.02, out = [];
    if (kind === "corners") {
      out = [{x: m, y: m}, {x: 1 - w - m, y: m}, {x: m, y: 1 - h - m - 0.06}, {x: 1 - w - m, y: 1 - h - m - 0.06}];
    } else if (kind === "right") {
      n = Math.min(n, 4); h = (1 - m * (n + 1) - 0.06) / n; w = h;
      for (var i = 0; i < n; i++) out.push({x: 1 - w - m, y: m + i * (h + m)});
    } else if (kind === "bottom") {
      n = Math.min(n, 5); w = (1 - m * (n + 1)) / n; h = w;
      for (var k = 0; k < n; k++) out.push({x: m + k * (w + m), y: 1 - h - m - 0.06});
    }
    boxes = out.map(function (p, i) {
      return {x: Math.round(p.x * 1000) / 1000, y: Math.round(p.y * 1000) / 1000,
              w: Math.round(w * 1000) / 1000, h: Math.round(h * 1000) / 1000, instrument: keep[i] || ""};
    });
    selected = -1;
    changed();
    renderBoxes();
  }

  // --- the cameras ---

  function loadNodeState() {
    if (!node) { labels = {}; program = ""; nodeCameras = []; return; }
    rpc("session_cameras").then(function (j) {
      nodeCameras = j.cameras || [];
      labels = {};
      nodeCameras.forEach(function (c) { labels[c[0]] = c[1]; });
      return rpc("get_program_camera");
    }).then(function (j) { program = j.camera || ""; }, function () {});
  }

  function loadCameras() {
    fetch("/cameras/data").then(function (r) { return r.json(); }).then(function (j) {
      var sel = $("st-node"), keep = node;
      sel.innerHTML = "";
      j.nodes.forEach(function (n) { var o = document.createElement("option"); o.value = n.id; o.textContent = n.label + (n.active ? " (in charge)" : ""); sel.appendChild(o); });
      var pick = j.nodes.find(function (n) { return n.id === keep; }) || j.nodes.find(function (n) { return n.active; }) || j.nodes[0];
      node = pick ? pick.id : null;
      if (pick) sel.value = pick.id;
      $("st-none").style.display = node ? "none" : "";
      if (node !== keep) loadNodeState();
      streaming = !!(j.streams && j.streams.length);
      // While streaming, the vault picks the camera (switching by itself): show its pick.
      if (streaming && j.streams[j.streams.length - 1].program_device) program = j.streams[j.streams.length - 1].program_device;
      var said = streaming ? j.streams.map(function (s) {
        return (s.dry_run ? "Dry run of " : "Streaming live: ") + s.session + " (showing " + s.program + ")";
      }).join(", ") + "." : "Not streaming right now.";
      $("st-live").textContent = said;
      $("st-live-status").textContent = said;
      $("st-preview").style.display = streaming ? "" : "none";
      var pictures = !streaming || Date.now() - lastPictures >= SLOW_MS;
      if (pictures) lastPictures = Date.now();

      if (!background && j.cameras.length) {
        var onAir = j.cameras.find(function (c) { return PREFIX + c.device_id === program; });
        background = (onAir || j.cameras[0]).device_id;
        renderBoxes();
      }
      var el = $("st-cams");
      if (!j.cameras.length) { el.innerHTML = "<p class='muted'>No phones connected.</p>"; return; }
      var empty = el.querySelector("p.muted");
      if (empty) empty.remove();
      j.cameras.forEach(function (c) {
        var device = PREFIX + c.device_id, id = "stc-" + c.device_id.replace(/[^\w-]/g, "_"), box = $(id);
        if (!box) {
          box = document.createElement("div");
          box.id = id;
          box.className = "cam";
          box.innerHTML = "<img><p class='small'><b></b> <span class='pill'></span><br><button class='air'></button></p>";
          box.addEventListener("click", function (ev) {
            if (ev.target.tagName === "BUTTON") return;
            background = c.device_id;
            renderBoxes();
            Array.prototype.forEach.call(el.children, function (x) { x.classList.toggle("bg", x === box); });
          });
          box.querySelector("button").addEventListener("click", function () {
            rpc("set_program_camera", {camera: device}).then(function () { program = device; }, function (e) { status(e.message, true); });
          });
          el.appendChild(box);
        }
        box.classList.toggle("bg", c.device_id === background);
        if (pictures) box.querySelector("img").src = "/cameras/" + encodeURIComponent(c.device_id) + "/preview.jpg?" + Date.now();
        box.querySelector("b").textContent = labels[device] || c.client_name;
        var on = device === program, pill = box.querySelector(".pill"), btn = box.querySelector("button");
        pill.textContent = on ? "● on the stream" : "";
        pill.style.display = on ? "" : "none";
        btn.textContent = on ? "Shown on the stream" : "Show on the stream";
        btn.disabled = on || !node;
        btn.classList.toggle("on", on);
        frameCamera(c, labels[device] || c.client_name, pictures, j);
      });
      Array.prototype.slice.call(el.children).forEach(function (b) {
        if (b.id && !j.cameras.some(function (c) { return "stc-" + c.device_id.replace(/[^\w-]/g, "_") === b.id; })) el.removeChild(b);
      });
      Array.prototype.slice.call($("st-framing").children).forEach(function (b) {
        if (b.id && !j.cameras.some(function (c) { return "stf-" + c.device_id.replace(/[^\w-]/g, "_") === b.id; })) b.remove();
      });
    }).catch(function () {}).then(function () { setTimeout(loadCameras, streaming ? 5000 : 2000); });
  }

  // Each phone's framing for the insets, for this setup (framing.js).
  function frameCamera(c, name, pictures, data) {
    var id = "stf-" + c.device_id.replace(/[^\w-]/g, "_"), box = $(id);
    if (!box) {
      box = document.createElement("div");
      box.id = id;
      box.frame = Framing.phoneCard(c.device_id, name);
      box.appendChild(box.frame.el);
      $("st-framing").appendChild(box);
      pictures = true;
    }
    box.frame.title(name);
    if (pictures) box.frame.img.src = "/cameras/" + encodeURIComponent(c.device_id) + "/preview.jpg?" + Date.now();
    box.frame.update(data);
  }

  // --- what's going out ---

  function loadPreview() {
    if (!streaming) { setTimeout(loadPreview, 1000); return; }
    var img = new Image();
    img.onload = img.onerror = function () {
      if (img.naturalWidth) $("st-preview").src = img.src;
      setTimeout(loadPreview, 1000);  // one at a time, never piling up on a slow link
    };
    img.src = "/streaming/preview.jpg?" + Date.now();
  }

  // --- keeping the screen awake ---
  //
  // The Wake Lock API, where the browser allows it (HTTPS or localhost
  // only); otherwise a tiny silent video playing on a loop, which browsers
  // also keep the screen awake for.

  var lock = null, awakeVideo = null;
  function awakeStatus(t) { $("st-awake-status").textContent = t ? "— " + t : ""; }
  function playVideo() {
    if (!awakeVideo) {
      awakeVideo = document.createElement("video");
      awakeVideo.src = "/streaming/keep-awake.mp4";
      awakeVideo.muted = true; awakeVideo.loop = true; awakeVideo.playsInline = true;
      awakeVideo.setAttribute("playsinline", "");
      awakeVideo.style.cssText = "position:fixed;right:0;bottom:0;width:2px;height:2px;opacity:0.01;pointer-events:none";
      document.body.appendChild(awakeVideo);
    }
    awakeVideo.play().then(function () {
      awakeStatus("on (a tiny video plays on a loop: this page isn't HTTPS, so the browser's screen wake lock isn't allowed here).");
    }, function () {
      awakeStatus("click anywhere on the page to turn it on (the browser wants a click first).");
      document.addEventListener("click", function once() { document.removeEventListener("click", once); if ($("st-awake").checked) playVideo(); });
    });
  }
  function keepAwake() {
    var on = $("st-awake").checked;
    try { localStorage.setItem("takeloom-keep-awake", on ? "1" : "0"); } catch (e) {}
    if (!on) {
      if (lock) { lock.release(); lock = null; }
      if (awakeVideo) awakeVideo.pause();
      awakeStatus("");
      return;
    }
    if (navigator.wakeLock && window.isSecureContext) {
      navigator.wakeLock.request("screen").then(function (l) {
        lock = l;
        awakeStatus("on.");
        l.addEventListener("release", function () { lock = null; });
      }, playVideo);
    } else {
      playVideo();
    }
  }
  // A wake lock is let go whenever the tab's hidden: take it again on return.
  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "visible" && $("st-awake").checked && !lock) keepAwake();
  });

  // The layout's background follows its camera's picture (rarely, while streaming).
  setInterval(function () {
    if (streaming && Date.now() - lastPictures > 1000) return;
    if (background && !drag) $("st-canvas").style.backgroundImage = "url('/cameras/" + encodeURIComponent(background) + "/preview.jpg?" + Date.now() + "')";
  }, 2000);

  // --- wiring ---

  $("st-node").addEventListener("change", function () { node = $("st-node").value; loadNodeState(); });
  $("st-save").addEventListener("click", save);
  $("st-key-show").addEventListener("change", function () { $("st-key").type = $("st-key-show").checked ? "text" : "password"; });
  ["st-key", "st-targets", "st-title", "st-desc", "st-credit-s", "st-sw-min", "st-sw-max", "st-fade"].forEach(function (id) { $(id).addEventListener("input", changed); });
  ["st-quality", "st-vis", "st-license", "st-auto", "st-footer", "st-dry", "st-insets-on", "st-border"].forEach(function (id) { $(id).addEventListener("change", changed); });
  $("st-add").addEventListener("click", function () {
    if (boxes.length >= maxInsets) return;
    var n = boxes.length;
    boxes.push({x: Math.min(0.74, 0.02 + 0.06 * n), y: Math.min(0.7, 0.02 + 0.06 * n), w: 0.24, h: 0.24, instrument: ""});
    selected = boxes.length - 1;
    changed();
    renderBoxes();
  });
  document.querySelectorAll("[data-layout]").forEach(function (b) {
    b.addEventListener("click", function () {
      if (b.getAttribute("data-layout") === "clear") { boxes = []; selected = -1; changed(); renderBoxes(); }
      else layout(b.getAttribute("data-layout"));
    });
  });
  $("st-boxes").addEventListener("change", function (ev) {
    var i = ev.target.getAttribute("data-i");
    if (i === null) return;
    boxes[+i].instrument = ev.target.value;
    changed();
    renderBoxes();
  });
  $("st-boxes").addEventListener("click", function (ev) {
    var i = ev.target.getAttribute("data-rm");
    if (i === null) return;
    boxes.splice(+i, 1);
    selected = -1;
    changed();
    renderBoxes();
  });
  window.addEventListener("beforeunload", function (ev) { if (dirty) { ev.preventDefault(); ev.returnValue = ""; } });

  var wantAwake = true;
  try { wantAwake = localStorage.getItem("takeloom-keep-awake") !== "0"; } catch (e) {}
  $("st-awake").checked = wantAwake;
  $("st-awake").addEventListener("change", keepAwake);
  keepAwake();
  loadSettings();
  loadCameras();
  loadPreview();
  setInterval(loadNodeState, 8000);
})();
