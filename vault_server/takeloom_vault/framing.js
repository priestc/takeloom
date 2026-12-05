// The inset framing editor (framing.py), shared by the session page, the
// Cameras page and the Streaming page: over a camera's picture, a click
// sets the center point (the spot an inset zooms in on), a drag draws the
// rectangle (the most of the camera an inset shows); a drag inside the
// rectangle moves it, a drag from the center point moves that.
var Framing = (function () {
  var MIN = 0.05, CLICK_PX = 5, DOT_PX = 14;
  var HELP = "Click the picture to set the center point, the spot an inset zooms in on: however far in it goes, " +
             "that spot stays in the middle. Drag to draw a rectangle, the most of the camera an inset ever shows " +
             "(optional); drag inside it to move it, or drag the center point to move that. Saved as soon as it's set.";

  if (!document.getElementById("fr-css")) {
    var css = document.createElement("style");
    css.id = "fr-css";
    css.textContent =
      ".fr-pic{position:relative;overflow:hidden;background:#000;border-radius:4px;touch-action:none;cursor:crosshair;" +
      "user-select:none;margin:.3em 0}" +
      ".fr-pic img,.fr-pic video{display:block;width:100%;height:auto;pointer-events:none}" +
      ".fr-sel{position:absolute;display:none;border:2px solid #fff;box-sizing:border-box;pointer-events:none;" +
      "box-shadow:0 0 0 9999px rgba(0,0,0,.5)}" +
      ".fr-dot{position:absolute;display:none;width:18px;height:18px;margin:-9px 0 0 -9px;border-radius:50%;" +
      "border:2px solid #fff;box-sizing:border-box;box-shadow:0 0 0 2px #000;pointer-events:none;" +
      "background:radial-gradient(circle,#ff3b30 0 3px,transparent 3.5px)}" +
      ".fr-warn{color:#d97a00;font-weight:600}.fr-bad{color:#d33}";
    document.head.appendChild(css);
  }

  function clamp(v) { return Math.max(0, Math.min(1, v)); }
  function norm(v) { return {crop: (v && v.crop) || null, center: (v && v.center) || null}; }

  // `pic`: a box holding the picture (an <img> or <video>, sized to it).
  // onChange(value) once each click or drag is done.
  function editor(pic, onChange) {
    var sel = document.createElement("div"), dot = document.createElement("div");
    sel.className = "fr-sel"; dot.className = "fr-dot";
    pic.classList.add("fr-pic");
    pic.appendChild(sel); pic.appendChild(dot);
    var value = norm(null), drag = null;

    function show(v) {
      var c = v.crop;
      sel.style.display = c ? "block" : "none";
      if (c) {
        sel.style.left = c.x * 100 + "%"; sel.style.top = c.y * 100 + "%";
        sel.style.width = c.w * 100 + "%"; sel.style.height = c.h * 100 + "%";
      }
      dot.style.display = v.center ? "block" : "none";
      if (v.center) { dot.style.left = v.center.x * 100 + "%"; dot.style.top = v.center.y * 100 + "%"; }
    }
    function at(e) {
      var r = pic.getBoundingClientRect();
      return {x: clamp((e.clientX - r.left) / r.width), y: clamp((e.clientY - r.top) / r.height), r: r};
    }
    pic.addEventListener("pointerdown", function (e) {
      if (e.button) return;
      e.preventDefault(); e.stopPropagation();
      pic.setPointerCapture(e.pointerId);
      var p = at(e), c = value.crop, ctr = value.center, mode = "draw";
      if (ctr && Math.hypot((p.x - ctr.x) * p.r.width, (p.y - ctr.y) * p.r.height) <= DOT_PX) mode = "center";
      else if (c && p.x > c.x && p.x < c.x + c.w && p.y > c.y && p.y < c.y + c.h) mode = "move";
      drag = {from: p, sx: e.clientX, sy: e.clientY, moved: false, mode: mode, v: value};
    });
    pic.addEventListener("pointermove", function (e) {
      if (!drag) return;
      if (!drag.moved && Math.hypot(e.clientX - drag.sx, e.clientY - drag.sy) < CLICK_PX) return;
      drag.moved = true;
      var p = at(e), v;
      if (drag.mode === "center") v = {crop: value.crop, center: {x: p.x, y: p.y}};
      else if (drag.mode === "move") {
        var o = value.crop;
        v = {center: value.center, crop: {x: clamp(Math.min(1 - o.w, o.x + p.x - drag.from.x)),
                                          y: clamp(Math.min(1 - o.h, o.y + p.y - drag.from.y)), w: o.w, h: o.h}};
      } else {
        v = {center: value.center, crop: {x: Math.min(p.x, drag.from.x), y: Math.min(p.y, drag.from.y),
                                          w: Math.abs(p.x - drag.from.x), h: Math.abs(p.y - drag.from.y)}};
      }
      drag.v = v; show(v);
    });
    function end(e, cancelled) {
      var d = drag; drag = null;
      if (!d || cancelled) { show(value); return; }
      var v;
      if (!d.moved) { var p = at(e); v = {crop: value.crop, center: {x: p.x, y: p.y}}; }  // a click: the center point
      else if (d.mode === "draw" && (d.v.crop.w < MIN || d.v.crop.h < MIN)) { show(value); return; }
      else v = d.v;
      value = v; show(v); onChange(v);
    }
    pic.addEventListener("pointerup", function (e) { end(e, false); });
    pic.addEventListener("pointercancel", function (e) { end(e, true); });
    pic.addEventListener("click", function (e) { e.stopPropagation(); });
    return {
      set: function (v) { if (!drag) { value = norm(v); show(value); } },
      get: function () { return value; }
    };
  }

  function describe(v) {
    v = norm(v);
    if (!v.center) return "<span class='fr-warn'>⚠ No center point: click the picture to set one.</span>";
    return "Center point set" + (v.crop ? ", within the rectangle." : "; the whole picture.");
  }

  // A camera's framing, with its picture (`media`, an <img> or <video>),
  // buttons and a line saying how it stands. opts: {title, media, value,
  // save(value) -> Promise of the saved value, describe(value) -> html,
  // extra: an element under the picture}.
  function card(opts) {
    var el = document.createElement("div");
    el.className = "fr-card";
    var head = document.createElement("div");
    head.className = "small";
    head.innerHTML = "<b></b>";
    head.querySelector("b").textContent = opts.title || "";
    var pic = document.createElement("div");
    pic.appendChild(opts.media);
    var foot = document.createElement("div");
    foot.className = "small";
    foot.innerHTML = "<button type='button' class='fr-whole'>Whole picture</button> " +
                     "<button type='button' class='fr-clear'>Clear</button> <span class='fr-msg'></span>";
    if (opts.title != null) el.appendChild(head);
    el.appendChild(pic);
    if (opts.extra) el.appendChild(opts.extra);
    el.appendChild(foot);
    var msg = foot.querySelector(".fr-msg"), say = opts.describe || describe, saved = norm(opts.value), saving = 0;
    function shown(v) {
      saved = norm(v);
      ed.set(saved);
      msg.innerHTML = say(saved);
      foot.querySelector(".fr-whole").disabled = !saved.crop;
      foot.querySelector(".fr-clear").disabled = !saved.crop && !saved.center;
    }
    function save(v) {
      v = norm(v);
      msg.textContent = "Saving…";
      saving++;
      opts.save(v.crop || v.center ? v : null).then(function (s) { saving--; shown(s); }, function (e) {
        saving--;
        shown(saved);
        msg.innerHTML = "<span class='fr-bad'>Not saved: " + String(e.message).replace(/</g, "&lt;") + "</span>";
      });
    }
    var ed = editor(pic, save);
    foot.querySelector(".fr-whole").onclick = function () { save({crop: null, center: saved.center}); };
    foot.querySelector(".fr-clear").onclick = function () { save(null); };
    shown(saved);
    return {el: el, set: function (v) { if (!saving) shown(v); },
            title: function (t) { head.querySelector("b").textContent = t; }};
  }

  function post(url, body) {
    return fetch(url, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)})
      .then(function (r) {
        return r.json().catch(function () { throw new Error(r.statusText); })
          .then(function (j) { if (!r.ok) throw new Error(j.error || r.statusText); return j; });
      });
  }

  function ago(at) {
    var m = Math.round((Date.now() / 1000 - at) / 60);
    if (m < 1) return "just now";
    if (m < 90) return m + " min ago";
    var h = Math.round(m / 60);
    return h < 48 ? h + " hours ago" : Math.round(h / 24) + " days ago";
  }

  // A phone's framing for this setup (the Cameras and Streaming pages),
  // over its live picture. Returns {el, img, update(data)}: data, the
  // page's GET /cameras/data.
  function phoneCard(deviceId, title) {
    var img = document.createElement("img");
    img.alt = "";
    var entry = null, hours = 12, session = "";
    function describePhone(v) {
      if (!v.center && !v.crop) {
        return "<span class='fr-warn'>⚠ Not framed for this setup: click its picture to set the center point.</span>";
      }
      var head = v.center ? "" : "<span class='fr-warn'>⚠ No center point: click the picture to set one.</span> ";
      if (entry && !entry.current) {
        return head + "<span class='fr-warn'>⚠ Framed " + ago(entry.at) + ", for an earlier setup: sessions it " +
               "records now don't get it. Set it again (or click Clear) for this one.</span>";
      }
      var left = entry ? Math.max(0, hours - (Date.now() / 1000 - entry.at) / 3600) : hours;
      var within = left >= 1.5 ? Math.round(left) + " hours" : Math.round(left * 60) + " min";
      return head + "Framed " + (entry ? ago(entry.at) : "just now") + ": kept for " +
             (session ? "the session it's recording (" + session.replace(/</g, "&lt;") + ") and any" : "the sessions") +
             " it starts recording in the next " + within + ".";
    }
    var c = card({
      title: title, media: img, value: null, describe: describePhone,
      save: function (v) {
        return post("/cameras/" + encodeURIComponent(deviceId) + "/framing", {framing: v}).then(function (j) {
          entry = j.framing;
          return entry;
        });
      }
    });
    return {
      el: c.el, img: img, title: c.title,
      update: function (data) {
        var e = (data.framing || {})[deviceId] || null;
        hours = data.setup_hours || hours;
        var rec = (data.recording || []).find(function (r) { return r.device_id === deviceId; });
        session = rec ? rec.session : "";
        entry = e;
        c.set(e);
      }
    };
  }

  return {editor: editor, card: card, phoneCard: phoneCard, post: post, describe: describe, HELP: HELP};
})();
