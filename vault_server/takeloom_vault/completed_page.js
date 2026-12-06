// The Completed Takes page (web.py's completed_page): the song list and a
// mixer that plays every take on a song together in the browser (Web
// Audio), from GET /completed/data. What takeloom's Completed Takes tab
// was (ui/completed_takes.py, ui/song_mixer.py, ui/backing_trim_editor.py).
(function () {
  "use strict";
  var COLORS = {
    "acoustic-guitar": "#2E7D32", "electric-guitar": "#43A047", "electric-bass": "#1565C0",
    "electric-bass-fretless": "#0D47A1", "drums": "#E65100", "midi-keyboard": "#C62828",
    "piano": "#C62828", "organ": "#AD1457"
  };
  var BACKING = "backing track", MAX_GAIN = 2.0, MIDI_LABEL = "midi-keyboard";
  var SOURCES = {inspiration: "Inspiration", youtube: "YouTube", upload: "Direct upload"};
  var $ = function (id) { return document.getElementById(id); };
  var data = {songs: [], projects: {}, pending: 0, compressor: {settings: {}, presets: {}, limits: {}}};
  var expanded = {};
  var ctx = null;
  var mixer = null; // {song, strips: [{key, label, filename|backing, buffer, gain, muted, solo, node}], ...}

  function el(tag, attrs, children) {
    var e = document.createElement(tag);
    for (var k in attrs || {}) {
      if (k === "text") e.textContent = attrs[k];
      else if (k.slice(0, 2) === "on") e.addEventListener(k.slice(2), attrs[k]);
      else e.setAttribute(k, attrs[k]);
    }
    (children || []).forEach(function (c) { if (c) e.appendChild(c); });
    return e;
  }
  function badge(label) {
    var b = el("span", {"class": "badge", text: label});
    b.style.background = label === BACKING ? "#444" : (COLORS[label] || "#616161");
    return b;
  }
  function media(rel) { return "/media/" + rel.split("/").map(encodeURIComponent).join("/"); }
  function fmt(s) {
    s = Math.max(0, s || 0);
    var m = Math.floor(s / 60), r = Math.floor(s % 60);
    return m + ":" + (r < 10 ? "0" : "") + r;
  }
  function ago(t) {
    if (!t) return "—";
    var d = Date.now() / 1000 - t;
    if (d < 60) return "just now";
    var units = [[60, "m"], [24, "h"], [30, "d"], [12.17, "mo"]], n = d / 60;
    for (var i = 0; i < units.length; i++) {
      if (n < units[i][0]) return Math.floor(n) + units[i][1] + " ago";
      n /= units[i][0];
    }
    return Math.floor(n) + "y ago";
  }
  function post(url, body) {
    return fetch(url, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)})
      .then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || r.statusText); return j; }); });
  }
  function status(text) { if ($("mx-status")) $("mx-status").textContent = text || ""; }

  // --- the song list ---

  function load(then) {
    $("ct-loaded").textContent = "Loading…";
    fetch("/completed/data").then(function (r) { return r.json(); }).then(function (j) {
      data = j;
      $("ct-loaded").textContent = "Loaded " + new Date().toLocaleTimeString([], {hour: "numeric", minute: "2-digit"});
      $("ct-pending").textContent = j.pending ? j.pending + " change" + (j.pending === 1 ? "" : "s") +
        " waiting for takeloom to pick up (on its next sync, or when a session opens)." : "";
      var sel = $("ct-project"), keep = sel.value;
      sel.innerHTML = "";
      sel.appendChild(el("option", {value: "", text: "All setlists"}));
      Object.keys(j.projects).sort().forEach(function (p) { sel.appendChild(el("option", {value: p, text: p})); });
      sel.value = keep in j.projects ? keep : "";
      renderCompressor();
      renderList();
      if (then) then();
    }).catch(function (e) { $("ct-loaded").textContent = "Couldn't load: " + e.message; });
  }

  function renderList() {
    var title = $("ct-title").value.trim().toLowerCase(), project = $("ct-project").value;
    var inProject = project ? new Set(data.projects[project] || []) : null;
    var body = $("ct-songs");
    body.innerHTML = "";
    var shown = 0;
    // Songs with a working title (being worked towards publishing) first,
    // by that title; then the rest as they come.
    var titledFirst = data.songs.filter(function (s) { return s.working_title; })
      .sort(function (a, b) { return a.working_title.localeCompare(b.working_title); })
      .concat(data.songs.filter(function (s) { return !s.working_title; }));
    titledFirst.forEach(function (song) {
      if (title && song.name.toLowerCase().indexOf(title) < 0 &&
          (song.working_title || "").toLowerCase().indexOf(title) < 0) return;
      if (inProject && !inProject.has(song.name)) return;
      shown++;
      var open = !!expanded[song.name];
      var toggle = el("span", {"class": "tri", text: open ? "▾" : "▸", onclick: function (ev) {
        ev.stopPropagation(); expanded[song.name] = !open; renderList();
      }});
      var badges = el("td", {}, song.takes.map(function (t) {
        if (!t.clip_places) return badge(t.instrument);
        // Its preferred take clipped (levels.py).
        return el("span", {title: "This " + t.instrument + " take clipped in " + t.clip_places + " place" +
                                  (t.clip_places === 1 ? "" : "s") + " as it was recorded"},
                  [badge(t.instrument), el("span", {style: "color:#b00020;font-weight:600", text: "⚠ "})]);
      }).concat(
        (song.requested || []).length ? [el("div", {"class": "small", style: "color:#c98a00",
          text: "take requested: " + song.requested.join(", ")})] : []));
      var row = el("tr", {"class": "song" + (mixer && mixer.song.name === song.name ? " on" : "") +
                                   (song.working_title ? " wt-row" : ""),
                          onclick: function () { loadSong(song.name, false); }}, [
        // Its working title once it has one (given in the mixer), else its name.
        el("td", {}, [toggle, el("b", {text: song.working_title || song.name, title: song.name,
                                       "class": song.working_title ? "wt-name" : ""}),
          el("div", {"class": "muted small", style: "margin-left:1.3em",
                     text: "Backing: " + (SOURCES[song.backing_source] || "—")})]),
        badges
      ]);
      body.appendChild(row);
      if (open) {
        song.takes.forEach(function (t) {
          body.appendChild(el("tr", {"class": "take"}, [
            el("td", {colspan: "2"}, [badge(t.instrument),
              el("span", {text: " take " + t.take_number + " · " + ago(t.recorded_at) + (t.has_video ? " · video" : "") +
                (t.available ? "" : " · audio not in the vault")}),
              t.clip_places ? el("span", {style: "color:#b00020;font-weight:600",
                                          text: " · ⚠ clipped in " + t.clip_places + " place" + (t.clip_places === 1 ? "" : "s")}) : null])
          ]));
        });
      }
    });
    $("ct-count").textContent = shown + (shown === data.songs.length ? "" : " of " + data.songs.length);
  }

  // A song's working title: its name in the list and on YouTube (the
  // upload's title and the video's footer). Given in the mixer; saved as
  // it's changed, Enter saves too.
  function workingTitle(song) {
    var input = el("input", {type: "text", maxlength: "100", placeholder: "Working title", "class": "wt",
                             onclick: function (ev) { ev.stopPropagation(); },
                             onkeydown: function (ev) { ev.stopPropagation(); if (ev.key === "Enter") input.blur(); }});
    input.value = song.working_title || "";
    input.addEventListener("change", function () {
      input.classList.remove("wt-saved", "wt-failed");
      post("/completed/working-title", {track_name: song.name, working_title: input.value}).then(function (j) {
        data.songs.forEach(function (s) { if (s.name === song.name) s.working_title = j.working_title; });
        song.working_title = j.working_title;
        input.value = j.working_title;
        renderList();
        if (mixer && mixer.song.name === song.name) $("mx-name").className = j.working_title ? "wt-name" : "";
        input.classList.add("wt-saved");
        input.title = "Saved";
      }, function (e) {
        input.classList.add("wt-failed");
        input.title = "Couldn't save: " + e.message;
      });
    });
    return input;
  }

  // --- the compressor, per instrument label (compressor.py) ---

  var COMP_FIELDS = [["threshold_db", "Threshold (dB)", 1], ["ratio", "Ratio", 0.5], ["attack_ms", "Attack (ms)", 1],
                     ["release_ms", "Release (ms)", 5], ["makeup_gain_db", "Makeup (dB)", 0.5]];
  function renderCompressor() {
    var box = $("ct-comp-table"), comp = data.compressor;
    box.innerHTML = "";
    var head = el("tr", {}, ["Instrument", "On", "Preset"].concat(COMP_FIELDS.map(function (f) { return f[1]; }), [""])
      .map(function (t) { return el("th", {text: t}); }));
    var body = el("tbody");
    Object.keys(comp.settings).forEach(function (label) {
      var s = comp.settings[label], note = el("span", {"class": "small"});
      var row = el("tr", {"class": s.enabled ? "" : "off"});
      var on = el("input", {type: "checkbox"}); on.checked = s.enabled;
      var preset = el("select");
      preset.appendChild(el("option", {value: "", text: "—"}));
      Object.keys(comp.presets).forEach(function (p) { preset.appendChild(el("option", {value: p, text: p})); });
      var inputs = {};
      COMP_FIELDS.forEach(function (f) {
        var lim = comp.limits[f[0]] || [0, 1000];
        inputs[f[0]] = el("input", {type: "number", min: String(lim[0]), max: String(lim[1]), step: String(f[2]), value: String(s[f[0]])});
      });
      function save(settings) {
        note.className = "small muted"; note.textContent = "Saving…";
        post("/completed/compressor", {label: label, settings: settings}).then(function (j) {
          comp.settings[label] = j.settings;
          on.checked = j.settings.enabled; row.className = j.settings.enabled ? "" : "off";
          COMP_FIELDS.forEach(function (f) { inputs[f[0]].value = String(j.settings[f[0]]); });
          note.className = "small saved"; note.textContent = "Saved";
          if (mixer && mixer.playing && mixer.strips.some(function (st) { return st.label === label; })) play(position());
        }, function (e) { note.className = "small failed"; note.textContent = "Couldn't save: " + e.message; });
      }
      function current() {
        var out = {enabled: on.checked};
        COMP_FIELDS.forEach(function (f) { out[f[0]] = parseFloat(inputs[f[0]].value); });
        return out;
      }
      on.addEventListener("change", function () { save(current()); });
      COMP_FIELDS.forEach(function (f) { inputs[f[0]].addEventListener("change", function () { preset.value = ""; save(current()); }); });
      // Picking a preset fills the values in and turns it on.
      preset.addEventListener("change", function () {
        var p = comp.presets[preset.value];
        if (p) save(Object.assign({}, p, {enabled: true}));
      });
      row.appendChild(el("td", {}, [badge(label)]));
      row.appendChild(el("td", {}, [on]));
      row.appendChild(el("td", {}, [preset]));
      COMP_FIELDS.forEach(function (f) { row.appendChild(el("td", {}, [inputs[f[0]]])); });
      row.appendChild(el("td", {}, [note]));
      body.appendChild(row);
    });
    box.appendChild(el("table", {}, [el("thead", {}, [head]), body]));
  }

  // --- the mixer ---

  function songNamed(name) { return data.songs.find(function (s) { return s.name === name; }); }

  function loadSong(name, autoplay) {
    var song = songNamed(name);
    stop();
    if (!song) { mixer = null; renderMixer(); return; }
    // "playback": big output buffers. Nothing here needs low latency, and
    // the default (interactive) ones crackle when the machine is busy.
    if (!ctx) ctx = new (window.AudioContext || window.webkitAudioContext)({latencyHint: "playback"});
    var mix = song.mix || {volumes: {}, muted: []};
    var labels = song.takes.map(function (t) { return t.instrument; });
    var strips = song.takes.filter(function (t) { return t.available; }).map(function (t, i) {
      var key = labels.filter(function (l) { return l === t.instrument; }).length === 1 ? t.instrument : t.instrument + " #" + (i + 1);
      // offset: seconds to skip at its start to line it up with the backing,
      // or (negative) to start it late — completed.py's _offset_seconds.
      return {key: key, label: t.instrument, take: t, offset: t.offset_seconds || 0,
              url: media("completed_takes/" + t.filename)};
    });
    var skipped = song.takes.filter(function (t) { return !t.available; }).map(function (t) { return t.instrument + ": not in the vault"; });
    if (song.backing_track) strips.push({key: BACKING, label: BACKING, backing: true,
      url: "/completed/backing/" + encodeURIComponent(song.backing_track)});
    strips.forEach(function (s) {
      s.gain = Math.min(MAX_GAIN, Math.max(0, mix.volumes[s.key] != null ? mix.volumes[s.key] : 1));
      // The backing track always starts muted: Unmute to hear it.
      s.muted = s.backing || mix.muted.indexOf(s.key) >= 0; s.solo = false;
    });
    var token = {};
    mixer = {song: song, strips: strips, token: token, playing: false, offset: song.trim_start_seconds, full: 0,
             trimStart: song.trim_start_seconds, trimEnd: song.trim_end_seconds, saved: null, skipped: skipped,
             base: song.mix ? "Saved mix applied" + (song.mix.saved_at ? " (" + new Date(song.mix.saved_at * 1000).toLocaleString() + ")" : "") : "No saved mix yet"};
    mixer.saved = stateKey();
    renderMixer();
    renderList();
    status("Loading takes…");
    Promise.all(strips.map(function (s) {
      return fetch(s.url).then(function (r) {
        if (!r.ok) throw new Error(r.status + " " + r.statusText);
        return r.arrayBuffer();
      }).then(function (buf) { return ctx.decodeAudioData(buf); })
        .then(function (b) { s.buffer = b; }, function (e) { s.error = e.message || String(e); });
    })).then(function () {
      if (mixer.token !== token) return;
      strips.forEach(function (s) { if (s.error) skipped.push(s.label + ": " + s.error); });
      mixer.strips = strips.filter(function (s) { return s.buffer; });
      mixer.full = Math.max.apply(null, [0].concat(mixer.strips.map(function (s) { return s.buffer.duration - (s.offset || 0); })));
      renderMixer();
      if (!mixer.strips.length) { status("None of this song's takes could be played" + (skipped.length ? ": " + skipped.join("; ") : ".")); return; }
      showBase();
      if (autoplay) play();
    });
  }

  function effectiveGains() {
    var anySolo = mixer.strips.some(function (s) { return s.solo; });
    return mixer.strips.map(function (s) { return s.muted || (anySolo && !s.solo) ? 0 : s.gain; });
  }
  function stateKey() {
    return JSON.stringify(mixer.strips.map(function (s) { return [s.key, Math.round(s.gain * 1000), s.muted]; }).sort());
  }
  function showBase() {
    var dirty = stateKey() !== mixer.saved;
    status(dirty ? "Unsaved changes" : mixer.base + (mixer.skipped.length ? " — skipped " + mixer.skipped.join("; ") : ""));
  }
  function windowEnd() { return Math.max(mixer.trimStart, mixer.full - mixer.trimEnd); }
  function position() {
    if (!mixer) return 0;
    return mixer.playing ? mixer.offset + (ctx.currentTime - mixer.startedAt) : mixer.offset;
  }
  function play(from) {
    if (!mixer || !mixer.strips.length) return;
    if (ctx.state === "suspended") ctx.resume();
    stopSources();
    var at = from != null ? from : position();
    if (at < mixer.trimStart || at >= windowEnd() - 0.05) at = mixer.trimStart;
    var gains = effectiveGains(), when = ctx.currentTime + 0.05;
    mixer.sources = mixer.strips.map(function (s, i) {
      var src = ctx.createBufferSource(), g = ctx.createGain(), head = src;
      src.buffer = s.buffer; g.gain.value = gains[i];
      if (s.take && s.take.norm_db) {
        // Its session's normalization (levels.py), before the compressor:
        // so 100% on every fader is the same loudness.
        head = ctx.createGain();
        head.gain.value = Math.pow(10, s.take.norm_db / 20);
        src.connect(head);
      }
      compressorChain(head, s.backing ? null : s.label).connect(g); g.connect(ctx.destination);
      s.node = g;
      var from = at + (s.offset || 0), dur = windowEnd() - at;
      if (from < 0) { dur += from; if (dur > 0) src.start(when - from, 0, dur); }
      else if (from < s.buffer.duration) src.start(when, from, dur);
      return src;
    });
    mixer.offset = at; mixer.startedAt = when; mixer.playing = true;
    tick();
  }
  // A take through its instrument's compressor (compressor.py), as Web
  // Audio's: hard knee, and makeup gain after it. Returns the chain's end.
  function compressorChain(src, label) {
    var c = label && data.compressor.settings[label];
    if (!c || !c.enabled) return src;
    var comp = ctx.createDynamicsCompressor(), makeup = ctx.createGain();
    comp.threshold.value = c.threshold_db; comp.knee.value = 0; comp.ratio.value = Math.min(20, c.ratio);
    comp.attack.value = Math.min(1, c.attack_ms / 1000); comp.release.value = Math.min(1, c.release_ms / 1000);
    makeup.gain.value = Math.pow(10, c.makeup_gain_db / 20);
    src.connect(comp); comp.connect(makeup);
    return makeup;
  }

  function stopSources() {
    if (mixer && mixer.sources) mixer.sources.forEach(function (s) { try { s.stop(); } catch (e) { /* never started */ } });
    if (mixer) mixer.sources = null;
  }
  function pause() { if (!mixer) return; mixer.offset = position(); mixer.playing = false; stopSources(); tick(); }
  function stop() { if (mixer) { stopSources(); mixer.playing = false; } }
  function applyGains() {
    if (!mixer) return;
    var gains = effectiveGains();
    mixer.strips.forEach(function (s, i) { if (s.node) s.node.gain.setTargetAtTime(gains[i], ctx.currentTime, 0.01); });
    mixer.strips.forEach(function (s) { if (s.pct) s.pct.textContent = Math.round(s.gain * 100) + "%"; });
    showBase();
  }
  function tick() {
    if (!mixer) return;
    var pos = position();
    if (mixer.playing && pos >= windowEnd()) { mixer.playing = false; mixer.offset = mixer.trimStart; stopSources(); pos = mixer.offset; }
    var seek = $("mx-seek");
    if (seek && !seek.dragging) {
      seek.min = mixer.trimStart; seek.max = windowEnd() || 1; seek.value = pos;
    }
    if ($("mx-time")) $("mx-time").textContent = fmt(pos - mixer.trimStart) + " / " + fmt(windowEnd() - mixer.trimStart);
    if ($("mx-play")) $("mx-play").textContent = mixer.playing ? "❚❚ Pause" : "▶ Play";
    if (mixer.playing) requestAnimationFrame(tick);
  }

  // "Request new take": asks for another take of this song on this
  // instrument; it shows up in a session started on "Requested takes" on
  // that instrument, and is answered (dropped) once a new take reaches the vault.
  function requestButton(song, label) {
    // A MIDI keyboard's takes are filed under its voice (piano, organ), so
    // a take is requested of the voice, never of the keyboard.
    if (label === MIDI_LABEL) return null;
    var on = (song.requested || []).indexOf(label) >= 0;
    return el("button", {"class": "small" + (on ? " req-on" : ""), style: "font-size:.75em;padding:.1em .4em",
      text: on ? "✓ Take requested" : "Request new take",
      title: on ? "A new take is asked for: click to stop asking" : "Ask for a new take of this song on " + label,
      onclick: function () { requestTake(song, label, !on); }});
  }
  function requestTake(song, label, wanted) {
    post("/completed/request-take", {track_name: song.name, instrument: label, requested: wanted}).then(function (j) {
      data.songs.forEach(function (s) { if (s.name === song.name) s.requested = j.requested; });
      song.requested = j.requested;
      if (mixer && mixer.song.name === song.name) { renderMixer(); applyGains(); }
      renderList();
    }, function (e) { status("Couldn't: " + e.message); });
  }
  function allLabels() {
    var seen = {};
    data.songs.forEach(function (s) { s.takes.forEach(function (t) { seen[t.instrument] = 1; }); });
    return Object.keys(seen).sort();
  }

  function takeChooser(label, takes, current) {
    var sel = el("select", {"class": "takesel"});
    takes.forEach(function (t) {
      sel.appendChild(el("option", {value: t.filename, text: "take " + t.take_number + (t.clip_places ? " ⚠ clipped" : "")}));
    });
    sel.appendChild(el("option", {value: "", text: "none"}));
    sel.value = current || "";
    sel.addEventListener("change", function () {
      var anyTake = mixer.song.takes[0].filename, wasPlaying = mixer.playing, name = mixer.song.name;
      status("Switching " + label + " take…");
      post("/completed/preferred-take", {take_filename: anyTake, instrument: label, new_filename: sel.value || null})
        .then(function () { load(function () { loadSong(name, wasPlaying); }); })
        .catch(function (e) { status("Could not change take: " + e.message); sel.value = current || ""; });
    });
    return sel;
  }

  // A take's normalization (its session's: levels.py), and any trouble with
  // how loud its session was recorded, linking to that session's advice.
  var LEVEL_PROBLEMS = {clipped: "clipped", quiet: "recorded very quietly", loud: "recorded very hot",
                        noisy: "noisy", unusual: "unusual level"};
  function levelNote(take) {
    if (!take) return null;
    if (take.norm_db == null) {
      return el("div", {"class": "small muted", title: "Its session hasn't been measured yet, so it plays as recorded.",
                        text: "not normalized"});
    }
    // Clipping has its own alert (clipAlert): not repeated here.
    var problems = (take.level_problems || []).filter(function (k) { return k !== "clipped"; })
      .map(function (k) { return LEVEL_PROBLEMS[k] || k; });
    // A take no session on the vault lists was measured on its own: no page to send you to.
    var href = take.session ? "/sessions/" + encodeURIComponent(take.session) + "#levels" : null;
    var amount = (take.norm_db >= 0 ? "up " : "down ") + Math.abs(take.norm_db).toFixed(1) + " dB";
    var line = el("div", {"class": "small"}, [
      el(href ? "a" : "span", {href: href || "", "class": "muted", style: "text-decoration:none",
               title: "Brought " + amount + " to the same loudness as every other take: " +
                      (href ? "its session's level, measured after it was recorded." :
                       "its own level (its session isn't on the vault, so it was measured by itself)."),
               text: "norm " + (take.norm_db >= 0 ? "+" : "") + take.norm_db.toFixed(1) + " dB"})
    ]);
    if (problems.length) {
      line.appendChild(el("br"));
      line.appendChild(el(href ? "a" : "span", {href: href || "", style: "color:#d97a00;font-weight:600;text-decoration:none",
                                title: href ? "What to do about it: on its session's page" :
                                       "Measured from the take itself: Solo it to hear whether it matters; Request new take to record it again.",
                                text: "⚠ " + problems.join(", ")}));
    }
    return line;
  }

  // A take that hit full scale as it was recorded (levels.py): the tops of
  // those notes are gone, which turning it down doesn't undo.
  var CLIP_ADVICE = "The tops of those notes were cut off as it was recorded; turning it down doesn't bring them back. " +
    "Solo it and listen at the loudest notes: a few short clips often can't be heard. If they can, pick another " +
    "take, Request new take, or repair it with a declipper (Audacity's Clip Fix, iZotope RX's De-clip).";
  function clipAlert(take) {
    if (!take || !take.clip_places) return null;
    return el("div", {"class": "small", title: CLIP_ADVICE,
                      style: "color:#fff;background:#b00020;border-radius:4px;padding:.15em .4em;margin:.2em 0;font-weight:600",
                      text: "⚠ Clipped in " + take.clip_places + " place" + (take.clip_places === 1 ? "" : "s")});
  }
  function clipBanner(strips) {
    var clipped = strips.filter(function (s) { return s.take && s.take.clip_places; });
    if (!clipped.length) return null;
    return el("div", {"class": "small", style: "border:1px solid #b00020;background:#b000200f;border-radius:6px;" +
                                               "padding:.4em .6em;margin:.4em 0"}, [
      el("b", {style: "color:#b00020", text: "⚠ Clipping: "}),
      document.createTextNode(clipped.map(function (s) {
        return "the " + s.label + " take (take " + s.take.take_number + ") hit full scale in " + s.take.clip_places +
               " place" + (s.take.clip_places === 1 ? "" : "s");
      }).join("; ") + ". " + CLIP_ADVICE)
    ]);
  }

  function renderMixer() {
    var box = $("mixer");
    box.innerHTML = "";
    if (!mixer) {
      box.appendChild(el("p", {"class": "muted", text: "Click a song to load its takes here."}));
      return;
    }
    var song = mixer.song;
    box.appendChild(el("h2", {}, [el("span", {id: "mx-name", text: song.name, "class": song.working_title ? "wt-name" : ""})]));
    var wt = workingTitle(song);
    wt.style.width = "auto";
    wt.style.flex = "1";
    box.appendChild(el("div", {"class": "transport"}, [el("label", {"class": "small", text: "Working title"}), wt]));
    var seek = el("input", {type: "range", id: "mx-seek", step: "0.01", min: "0", max: "1", value: "0"});
    seek.addEventListener("input", function () { seek.dragging = true; $("mx-time").textContent = fmt(seek.value - mixer.trimStart); });
    seek.addEventListener("change", function () {
      seek.dragging = false;
      var v = parseFloat(seek.value);
      if (mixer.playing) play(v); else { mixer.offset = v; tick(); }
    });
    box.appendChild(el("div", {"class": "transport"}, [
      el("button", {id: "mx-play", "class": "ok", text: "▶ Play", onclick: function () { mixer.playing ? pause() : play(); }}),
      seek, el("span", {id: "mx-time", "class": "small muted"})
    ]));
    var banner = clipBanner(mixer.strips);
    if (banner) box.appendChild(banner);
    var strips = el("div", {"class": "strips"});
    var ordered = mixer.strips.filter(function (s) { return s.backing; }).concat(mixer.strips.filter(function (s) { return !s.backing; }));
    ordered.forEach(function (s) {
      var pct = el("div", {"class": "pct", text: Math.round(s.gain * 100) + "%"});
      s.pct = pct;
      var fader = el("input", {type: "range", "class": "fader", min: "0", max: String(MAX_GAIN), step: "0.01", value: String(s.gain)});
      fader.addEventListener("input", function () { s.gain = parseFloat(fader.value); applyGains(); });
      fader.addEventListener("dblclick", function () { s.gain = 1; fader.value = "1"; applyGains(); });
      var mute = el("input", {type: "checkbox"}); mute.checked = s.muted;
      mute.addEventListener("change", function () { s.muted = mute.checked; applyGains(); });
      var solo = el("input", {type: "checkbox"});
      solo.addEventListener("change", function () { s.solo = solo.checked; applyGains(); });
      strips.appendChild(el("div", {"class": "strip"}, [
        pct, fader,
        el("label", {}, [mute, document.createTextNode(" Mute")]),
        el("label", {}, [solo, document.createTextNode(" Solo")]),
        badge(s.label),
        s.backing ? el("div", {"class": "muted small", text: "track"}) : takeChooser(s.label, s.take.alternates, s.take.filename),
        s.backing ? null : requestButton(song, s.label),
        s.backing ? null : clipAlert(s.take),
        s.backing ? null : levelNote(s.take),
        s.take && s.take.glitches ? el("div", {"class": "small", style: "color:#b00020",
          title: "The audio dropped out while this take was recorded: it may be out of time after that point.",
          text: "⚠ " + s.take.glitches + " dropout" + (s.take.glitches === 1 ? "" : "s")}) : null
      ].filter(Boolean)));
    });
    // Labels with takes on file but none preferred: just the chooser, to pick one again.
    Object.keys(song.unpreferred || {}).forEach(function (label) {
      strips.appendChild(el("div", {"class": "strip empty"}, [badge(label), takeChooser(label, song.unpreferred[label], null),
                                                              requestButton(song, label)]));
    });
    // An instrument that hasn't played it yet, asked for.
    var have = {};
    mixer.strips.forEach(function (s) { have[s.label] = 1; });
    Object.keys(song.unpreferred || {}).forEach(function (l) { have[l] = 1; });
    (song.requested || []).forEach(function (l) {
      if (!have[l]) { have[l] = 1; strips.appendChild(el("div", {"class": "strip empty"}, [badge(l), requestButton(song, l)])); }
    });
    var others = allLabels().filter(function (l) { return !have[l] && l !== MIDI_LABEL; });
    if (others.length) {
      var pick = el("select", {}, [el("option", {value: "", text: "Request a take on…"})].concat(
        others.map(function (l) { return el("option", {value: l, text: l}); })));
      pick.addEventListener("change", function () { if (pick.value) requestTake(song, pick.value, true); });
      strips.appendChild(el("div", {"class": "strip empty"}, [pick]));
    }
    box.appendChild(strips);
    var nextNote = el("span", {id: "mx-export", "class": "small"});
    box.appendChild(el("div", {"class": "buttons"}, [
      el("button", {text: "Save mix", onclick: saveMix}),
      el("button", {text: "Reset to 100%", onclick: function () {
        mixer.strips.forEach(function (s) { s.gain = 1; s.muted = false; s.solo = false; });
        renderMixer(); applyGains();
      }}),
      el("button", {id: "mx-export-btn", "class": "ok", text: "Video mix →", onclick: videoMix,
                    title: "Mix the song's audio (without the backing track) and go on to cut its video, then export it"}),
      nextNote
    ]));
    box.appendChild(el("p", {id: "mx-status", "class": "muted small"}));
    box.appendChild(trimEditor());
    showBase();
    tick();
  }

  function saveMix() {
    var volumes = {}, muted = [];
    mixer.strips.forEach(function (s) { volumes[s.key] = Math.round(s.gain * 1000) / 1000; if (s.muted) muted.push(s.key); });
    var m = mixer, state = stateKey();
    status("Saving…");
    post("/completed/mix", {track_name: m.song.name, volumes: volumes, muted: muted}).then(function (saved) {
      m.song.mix = saved;
      if (mixer !== m) return;
      m.saved = state;
      m.base = "Mix saved " + new Date().toLocaleTimeString([], {hour: "numeric", minute: "2-digit"});
      showBase();
    }).catch(function (e) { status("Could not save: " + e.message); });
  }

  // On to the song's video (song_video.py): the vault mixes these takes
  // as they're set here — never the backing track — then the video mixer
  // opens, and after it the export page.
  function videoMix() {
    var gains = effectiveGains(), m = mixer;
    var tracks = m.strips.map(function (s, i) {
      return s.backing ? null : {filename: s.take.filename, label: s.label, gain: gains[i]};
    }).filter(Boolean);
    $("mx-export-btn").disabled = true;
    $("mx-export").textContent = " Mixing the takes from their original recordings…";
    post("/song/prepare", {song: m.song.name, tracks: tracks, trim_start_seconds: m.trimStart, trim_end_seconds: m.trimEnd})
      .then(function () { pollPrepare(m); })
      .catch(function (e) { $("mx-export").textContent = " Couldn't mix: " + e.message; $("mx-export-btn").disabled = false; });
  }
  function pollPrepare(m) {
    fetch("/song/prepare-status?song=" + encodeURIComponent(m.song.name)).then(function (r) { return r.json(); }).then(function (st) {
      if (st.state === "mixing") { setTimeout(function () { pollPrepare(m); }, 1500); return; }
      if (st.state === "done") { location.href = "/song/video?song=" + encodeURIComponent(m.song.name); return; }
      if (mixer !== m) return;
      $("mx-export-btn").disabled = false;
      $("mx-export").textContent = " Couldn't mix: " + (st.error || st.state);
    });
  }

  function trimEditor() {
    var details = el("details", {"class": "trim"});
    var start = el("input", {type: "number", min: "0", step: "0.1", value: String(mixer.trimStart)});
    var end = el("input", {type: "number", min: "0", step: "0.1", value: String(mixer.trimEnd)});
    var note = el("span", {"class": "small muted"});
    function live() {
      var s = Math.max(0, parseFloat(start.value) || 0), e = Math.max(0, parseFloat(end.value) || 0);
      if (mixer.full && s + e >= mixer.full) { note.textContent = "That leaves nothing of the song."; return null; }
      mixer.trimStart = s; mixer.trimEnd = e;
      note.textContent = mixer.full ? "Plays " + fmt(mixer.full - s - e) + " of " + fmt(mixer.full) + "." : "";
      tick();
      return [s, e];
    }
    start.addEventListener("input", live); end.addEventListener("input", live);
    details.appendChild(el("summary", {text: "Trim song"}));
    details.appendChild(el("p", {"class": "small muted", text: "Crops the backing track's intro/outro, for every take of this song. " +
      "Non-destructive: the files are untouched."}));
    details.appendChild(el("div", {"class": "trimrow"}, [
      el("label", {}, [document.createTextNode("Cut from start (s) "), start]),
      el("button", {text: "▶ Preview start", onclick: function () { if (live()) play(mixer.trimStart); }}),
      el("label", {}, [document.createTextNode("Cut from end (s) "), end]),
      el("button", {text: "▶ Preview end", onclick: function () { if (live()) play(Math.max(mixer.trimStart, windowEnd() - 5)); }}),
      el("button", {"class": "ok", text: "Save trim", onclick: function () {
        var v = live();
        if (!v) return;
        var name = mixer.song.name;
        note.textContent = "Saving…";
        post("/completed/trim", {take_filename: mixer.song.takes[0].filename, trim_start_seconds: v[0], trim_end_seconds: v[1]})
          .then(function () {
            mixer.song.trim_start_seconds = v[0]; mixer.song.trim_end_seconds = v[1];
            note.textContent = "Saved — takeloom picks it up on its next sync.";
            load();
          })
          .catch(function (e) { note.textContent = "Could not save trim: " + e.message; });
      }}),
      note
    ]));
    return details;
  }

  document.addEventListener("keydown", function (e) {
    if (e.code === "Space" && mixer && !/INPUT|SELECT|TEXTAREA|BUTTON/.test(document.activeElement.tagName)) {
      e.preventDefault(); mixer.playing ? pause() : play();
    }
  });
  $("ct-title").addEventListener("input", renderList);
  $("ct-project").addEventListener("change", renderList);
  $("ct-reload").addEventListener("click", function () {
    var name = mixer && mixer.song.name;
    load(function () { if (name && !(mixer && mixer.playing)) loadSong(name, false); });
  });
  renderMixer();
  load();
})();
