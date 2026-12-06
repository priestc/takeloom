// The Setlists page (web.py's projects_page). Setlists are the vault's: made
// and edited here, and only here (setlists.py, through /setlists/*). No
// recording node is involved: a node pulls them, and a session on it plays
// Up next, made by the vault from the instrument's requested takes and its
// overflow setlist (the cards at the top). LABEL_COLORS comes from web.py.
(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  var COLORS = window.LABEL_COLORS || {};
  var project = "", setlist = null, busy = false;
  var data = {setlists: [], overflow: {}, instruments: []};  // GET /setlists/data
  var requests = {requests: {}, songs: []};                  // GET /completed/requests
  var titles = {};  // {song name: working title}: marked (.wt-name) and listed first wherever songs are picked
  var titled = [];  // songs with takes and a working title (the "By working title" tab)
  var timers = {};

  function el(tag, attrs, children) {
    var e = document.createElement(tag);
    for (var k in attrs || {}) {
      if (k === "text") e.textContent = attrs[k];
      else if (k.slice(0, 2) === "on") e.addEventListener(k.slice(2), attrs[k]);
      else e.setAttribute(k, attrs[k]);
    }
    (children || []).forEach(function (c) { if (c) e.appendChild(typeof c === "string" ? document.createTextNode(c) : c); });
    return e;
  }
  function getJSON(url) {
    return fetch(url).then(function (r) {
      return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || r.statusText); return j; });
    });
  }
  function postJSON(url, body) {
    return fetch(url, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)})
      .then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || r.statusText); return j; }); });
  }
  function q(params) {
    return Object.keys(params).map(function (k) { return k + "=" + encodeURIComponent(params[k]); }).join("&");
  }
  function debounce(key, fn) { clearTimeout(timers[key]); timers[key] = setTimeout(fn, 250); }
  function say(id, text, bad) { var s = $(id); s.textContent = text || ""; s.style.color = bad ? "#d33" : ""; }
  function status(text, bad) { say("pj-status", text, bad); }
  function rqStatus(text, bad) { say("rq-status", text, bad); }
  function fmt(s) { s = Math.round(s || 0); return s ? Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0") : ""; }
  function songName(t) { return (t.artist || "Unknown") + " - " + (t.title || "Unknown") + (t.year ? " (" + t.year + ")" : ""); }
  function color(label) { return COLORS[label] || "#616161"; }
  function songLabel(name, extra) {
    var t = titles[name];
    if (!t) return el("span", {}, [el("b", {text: name}), extra || null]);
    return el("span", {}, [el("b", {"class": "wt-name", text: t, title: name}),
      t !== name ? el("span", {"class": "wt-was", text: "  " + name}) : null, extra || null]);
  }
  function titledFirst(list, nameOf) {
    return list.filter(function (x) { return titles[nameOf(x)]; }).concat(list.filter(function (x) { return !titles[nameOf(x)]; }));
  }

  // --- loading ---

  function loadData() {
    return getJSON("/setlists/data").then(function (j) {
      data = j; renderCards(); renderPicker();
    }).catch(function (e) { status("Couldn't load the setlists: " + e.message, true); });
  }
  function loadRequests() {
    return getJSON("/completed/requests").then(function (j) { requests = j; renderCards(); })
      .catch(function (e) { $("rq-cards").textContent = "Couldn't load them: " + e.message; });
  }
  function loadTitles() {
    return getJSON("/completed/working-titles").then(function (j) {
      titles = j.titles || {}; renderCards(); render();
    }, function () {});
  }
  function loadTitled() {
    getJSON("/completed/titled").then(function (j) { titled = j.songs || []; renderTitled(); })
      .catch(function (e) { $("wt-list").textContent = "Couldn't load them: " + e.message; });
  }

  // --- by instrument: its requested takes, then its overflow setlist ---
  // One card per instrument (as the nodes last said they have them, kept by
  // the vault, and any other with takes still requested of it), in the
  // order a session on it plays them.

  function cardLabels() {
    var seen = {}, out = [];
    (data.instruments || []).forEach(function (l) { if (l && !seen[l]) { seen[l] = 1; out.push(l); } });
    var known = Object.assign({}, seen);
    Object.keys(requests.requests || {}).forEach(function (l) {
      if (!seen[l] && requests.requests[l].length) { seen[l] = 1; out.push(l); }
    });
    return {labels: out.sort(), known: known};
  }
  function requestTake(song, label, wanted, track) {
    rqStatus("Saving…");
    return postJSON("/completed/request-take", {track_name: song, instrument: label, requested: wanted, track: track || null})
      .then(function () { rqStatus(""); loadData(); return loadRequests(); },
            function (e) { rqStatus("Couldn't: " + e.message, true); });
  }
  function renderCards() {
    var box = $("rq-cards");
    // Keep what's being typed into a card's search box across a redraw.
    var focused = document.activeElement && document.activeElement.getAttribute("data-rq");
    var typed = focused ? document.activeElement.value : "";
    box.innerHTML = "";
    var c = cardLabels();
    if (!c.labels.length) {
      box.appendChild(el("p", {"class": "muted small",
        text: "No instruments yet: each recording node says which it has as it connects to the vault."}));
      return;
    }
    c.labels.forEach(function (label) {
      var card = instrumentCard(label, !!c.known[label]);
      box.appendChild(card);
      if (focused === label) {
        var input = card.querySelector("input[data-rq]");
        input.value = typed; input.focus();
      }
    });
  }
  function instrumentCard(label, known) {
    var songs = (requests.requests || {})[label] || [];
    var c = color(label);
    var list = el("ol", {"class": "rq-list"}, songs.map(function (song, i) {
      return el("li", {}, [el("span", {"class": "rq-n", text: String(i + 1)}),
        el("span", {"class": "rq-song"}, [songLabel(song)]),
        el("button", {"class": "rq-x", text: "×", title: "Stop asking for a new " + label + " take of this",
                      onclick: function () { requestTake(song, label, false); }})]);
    }));
    var card = el("div", {"class": "rq-card" + (known ? "" : " off")}, [
      el("div", {"class": "rq-head"}, [el("span", {"class": "rq-inst", text: label}),
        songs.length ? el("span", {"class": "rq-count", text: songs.length + " requested"}) : null,
        known ? null : el("span", {"class": "muted small", text: "on no node"})]),
      songs.length ? list : el("p", {"class": "muted small rq-empty", text: "No takes requested."}),
      known ? addBox(label, songs) : null,
      known ? overflowPicker(label, songs.length) : null]);
    card.style.setProperty("--inst", c);
    return card;
  }
  // A song to ask for: one with takes already, or any on the inspiration
  // server (made a setlist entry, in "Requested songs"). Picking one asks for it.
  function addBox(label, have) {
    var input = el("input", {"data-rq": label, autocomplete: "off",
                             placeholder: "+ Request a song: one with takes, or from the inspiration server"});
    var list = el("div", {"class": "list"});
    var items = [];
    function pick(it) {
      list.innerHTML = ""; input.value = "";
      if (have.indexOf(it.text) >= 0) { rqStatus("That's already requested on " + label + ".", true); return; }
      requestTake(it.text, label, true, it.track);
    }
    function show(found, v) {
      if (input.value.trim() !== v) return;  // typed on since
      items = titledFirst(found, function (it) { return it.text; }).slice(0, 15);
      list.innerHTML = "";
      items.forEach(function (it) {
        var asked = have.indexOf(it.text) >= 0;
        list.appendChild(el("div", {"class": "sugg" + (asked ? " muted" : ""), onmousedown: function (ev) { ev.preventDefault(); pick(it); }},
          [songLabel(it.text, el("span", {"class": "muted small",
            text: asked ? "  · already requested" : it.track ? "  · inspiration server" : "  · has takes"}))]));
      });
      if (!items.length) list.appendChild(el("div", {"class": "muted small", style: "padding:.25em .5em", text: "No song matches."}));
    }
    input.addEventListener("input", function () {
      var v = input.value.trim(), lc = v.toLowerCase();
      debounce("rq-" + label, function () {
        if (!v) { list.innerHTML = ""; items = []; return; }
        var local = (requests.songs || []).filter(function (s) {
          return s.name.toLowerCase().indexOf(lc) >= 0 || (s.working_title || "").toLowerCase().indexOf(lc) >= 0;
        }).map(function (s) { return {text: s.name, track: null}; });
        show(local, v);
        getJSON("/setlists/titles?" + q({q: v})).then(function (j) {
          var seen = {};
          local.forEach(function (it) { seen[it.text] = 1; });
          show(local.concat((j.suggestions || []).filter(function (t) { return !seen[songName(t)]; })
            .map(function (t) { return {text: songName(t), track: t}; })), v);
        }, function () {});
      });
    });
    input.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter" && items.length) { ev.preventDefault(); pick(items[0]); }
      if (ev.key === "Escape") { list.innerHTML = ""; input.blur(); }
    });
    input.addEventListener("blur", function () { setTimeout(function () { list.innerHTML = ""; }, 150); });
    return el("div", {"class": "ac rq-add"}, [input, list]);
  }
  function overflowPicker(label, requested) {
    var mine = (data.overflow || {})[label] || "";
    var sel = el("select", {}, [el("option", {value: "", text: "nothing: just its requested takes"})]
      .concat(data.setlists.map(function (p) { return el("option", {value: p, text: p}); })));
    if (mine && data.setlists.indexOf(mine) < 0) sel.appendChild(el("option", {value: mine, text: mine + " (gone)"}));
    sel.value = mine;
    var st = el("span", {"class": "muted small"});
    sel.addEventListener("change", function () {
      st.textContent = "Saving…";
      postJSON("/completed/overflow-setlist", {instrument: label, setlist: sel.value})
        .then(function (j) { data.overflow = j.overflow; st.textContent = "Saved"; },
              function (e) { st.textContent = "Couldn't: " + e.message; loadData(); });
    });
    return el("div", {"class": "rq-then"}, [el("span", {"class": "muted", text: requested ? "Then plays" : "Plays"}), sel, st]);
  }

  // --- the setlists ---

  function renderPicker() {
    var sel = $("pj-project"), keep = project || localStorage.getItem("tl-project") || "";
    sel.innerHTML = "";
    data.setlists.forEach(function (p) { sel.appendChild(el("option", {value: p, text: p})); });
    var next = data.setlists.indexOf(keep) >= 0 ? keep : (data.setlists[0] || "");
    $("pj-main").style.display = next ? "" : "none";
    $("pj-none").style.display = next ? "none" : "";
    sel.value = next;
    if (next !== project || !setlist) { project = next; loadSetlist(); }
    $("add-target").textContent = project ? "“" + project + "”" : "";
  }
  function loadSetlist() {
    if (!project) { setlist = null; render(); return Promise.resolve(); }
    try { localStorage.setItem("tl-project", project); } catch (e) { /* private mode */ }
    $("add-target").textContent = "“" + project + "”";
    status("Loading…");
    return getJSON("/setlists/setlist?" + q({name: project})).then(function (j) {
      setlist = j.setlist; render(); renderTitled(); status("");
    }).catch(function (e) { setlist = null; render(); status("Couldn't load the setlist: " + e.message, true); });
  }
  function save() {
    busy = true; status("Saving…");
    return postJSON("/setlists/save", {setlist: project, data: setlist}).then(function () {
      busy = false; status("Saved."); setTimeout(function () { if (!busy) status(""); }, 2000);
      return true;
    }).catch(function (e) { busy = false; status("Not saved: " + e.message, true); loadSetlist(); return false; });
  }
  function newSetlist() {
    var name = (prompt("New setlist's name:") || "").trim();
    if (!name) return;
    postJSON("/setlists/create", {setlist: name}).then(function (j) {
      data = j; project = j.name; setlist = null; renderPicker(); renderCards(); status("Made “" + j.name + "”.");
    }, function (e) { status("Couldn't make it: " + e.message, true); });
  }
  function renameSetlist() {
    if (!project) return;
    var name = (prompt("Rename “" + project + "” to:", project) || "").trim();
    if (!name || name === project) return;
    postJSON("/setlists/rename", {setlist: project, new_name: name}).then(function (j) {
      data = j; project = j.name; renderPicker(); renderCards(); status("Renamed.");
    }, function (e) { status("Couldn't rename it: " + e.message, true); });
  }
  function deleteSetlist() {
    if (!project) return;
    var users = Object.keys(data.overflow || {}).filter(function (l) { return data.overflow[l] === project; });
    if (!confirm("Delete the setlist “" + project + "”?" + (users.length ? "\n\nIt's the overflow setlist of " +
        users.join(", ") + ": they'll play just their requested takes." : "") + "\n\nThe songs' takes are kept.")) return;
    postJSON("/setlists/delete", {setlist: project}).then(function (j) {
      data = j; project = ""; setlist = null; renderPicker(); renderCards(); status("Deleted.");
    }, function (e) { status("Couldn't delete it: " + e.message, true); });
  }

  function render() {
    var body = $("pj-tracks");
    body.innerHTML = "";
    if (!setlist) { $("pj-count").textContent = ""; return; }
    var tracks = setlist.tracks || [];
    renderPlayMode();
    var total = tracks.reduce(function (a, t) { return a + (+t.duration_seconds || 0); }, 0);
    $("pj-count").textContent = tracks.length + " song" + (tracks.length === 1 ? "" : "s") + (total ? " · " + fmt(total) : "");
    var setSel = $("ss-target");
    setSel.innerHTML = "";
    setSel.appendChild(el("option", {value: "", text: "a new song set"}));
    if (!tracks.length) body.appendChild(el("tr", {}, [el("td", {colspan: "5", "class": "muted",
      text: "No songs yet: add some below."})]));
    tracks.forEach(function (t, i) {
      var isSet = t.is_inspiration_filter;
      if (isSet) setSel.appendChild(el("option", {value: String(i), text: "“" + t.name + "”"}));
      var source = isSet ? "song set · " + (t.song_set || []).length + " songs" :
        t.inspiration_track_id ? "inspiration" : (t.source || "upload");
      var actions = el("td", {style: "white-space:nowrap"}, [
        el("button", {text: "↑", title: "Move up", onclick: function () { move(i, -1); }}),
        el("button", {text: "↓", title: "Move down", onclick: function () { move(i, 1); }}),
        isSet ? el("button", {text: openSongs[i] ? "Hide songs" : "Songs", onclick: function () { toggleSongs(i); }}) :
          el("button", {text: "Rename", onclick: function () { rename(i); }}),
        el("button", {text: "Delete", onclick: function () { remove(i); }})]);
      var depth = isSet ? el("input", {type: "number", min: "1", max: String(Math.max(1, (t.song_set || []).length)),
                                       value: String(t.depth || 1), style: "width:3.5em", title: "Songs from this set played back to back",
                                       onchange: function (ev) { t.depth = Math.max(1, +ev.target.value || 1); save(); }}) : null;
      body.appendChild(el("tr", {"class": !isSet && titles[t.name] ? "wt-row" : ""}, [
        el("td", {"class": "muted", text: String(i + 1)}),
        el("td", {}, [isSet ? el("b", {text: t.name}) : songLabel(t.name)]),
        el("td", {"class": "muted small"}, [source, depth ? el("span", {}, [" · depth ", depth]) : null]),
        el("td", {"class": "muted small", text: fmt(t.duration_seconds)}), actions]));
      if (isSet && openSongs[i]) {
        body.appendChild(el("tr", {}, [el("td"), el("td", {colspan: "4"}, (t.song_set || []).map(function (s, k) {
          return el("div", {"class": "small"}, [el("button", {text: "×", title: "Remove from the set", onclick: function () {
            if (t.song_set.length <= 1) { status("A song set needs at least one song: delete the set instead.", true); return; }
            t.song_set.splice(k, 1); t.duration_seconds = avgDuration(t.song_set);
            t.depth = Math.min(t.depth || 1, t.song_set.length); save(); render(); }}), " ",
            songLabel(songName(s), s.duration ? el("span", {"class": "muted", text: "  " + fmt(s.duration)}) : null)]);
        }))]));
      }
    });
  }
  function avgDuration(songs) {
    var d = songs.map(function (s) { return +s.duration || 0; }).filter(function (x) { return x > 0; });
    return d.length ? d.reduce(function (a, b) { return a + b; }, 0) / d.length : 0;
  }
  // How a session plays it: in order, or shuffled for shuffle_minutes.
  function renderPlayMode() {
    var mins = +setlist.shuffle_minutes || 0;
    $("pj-mode").value = mins ? "shuffle" : "order";
    if (document.activeElement !== $("pj-minutes")) $("pj-minutes").value = String(mins || 60);
    $("pj-minutes-box").style.display = mins ? "" : "none";
  }
  function setPlayMode() {
    if (!setlist) return;
    if ($("pj-mode").value === "shuffle") {
      var m = Math.round(+$("pj-minutes").value || 0);
      if (m < 1) { status("Shuffle for at least a minute.", true); m = 60; }
      setlist.shuffle_minutes = m;
    } else {
      delete setlist.shuffle_minutes;
    }
    render(); save();
  }

  var openSongs = {};
  function toggleSongs(i) { openSongs[i] = !openSongs[i]; render(); }
  function move(i, d) {
    var t = setlist.tracks, j = i + d;
    if (j < 0 || j >= t.length) return;
    var x = t.splice(i, 1)[0]; t.splice(j, 0, x);
    openSongs = {}; render(); save();
  }
  function rename(i) {
    var t = setlist.tracks[i], name = (prompt("Song name:", t.name) || "").trim();
    if (!name || name === t.name) return;
    t.name = name; render(); save();
  }
  function remove(i) {
    if (!confirm("Remove “" + setlist.tracks[i].name + "” from the setlist?")) return;
    setlist.tracks.splice(i, 1); openSongs = {}; render(); save();
  }

  // --- adding ---

  function added(what) { return function () { status("Added " + what + "."); loadSetlist(); }; }
  function failed(e) { status("Couldn't add it: " + e.message, true); }

  function addFile() {
    var f = $("add-file").files[0];
    if (!f || !project) { status("Pick a file first.", true); return; }
    status("Uploading " + f.name + "…");
    fetch("/setlists/upload?" + q({setlist: project, name: f.name, track_name: $("add-file-name").value.trim()}),
          {method: "POST", body: f})
      .then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || r.statusText); return j; }); })
      .then(function () { $("add-file").value = ""; $("add-file-name").value = ""; added(f.name)(); }, failed);
  }
  function addYoutube() {
    var url = $("add-yt").value.trim(), name = project;
    if (!url || !name) { status("Paste a YouTube URL first.", true); return; }
    status("Downloading from YouTube on the vault…");
    postJSON("/setlists/add-youtube", {setlist: name, url: url}).then(function (j) {
      $("add-yt").value = "";
      (function poll() {
        getJSON("/setlists/youtube-status?" + q({job: j.job})).then(function (s) {
          if (s.state === "downloading") {
            status((s.message || "Downloading…") + (s.percent != null ? " " + Math.round(s.percent) + "%" : ""));
            setTimeout(poll, 1000);
          } else if (s.state === "done") {
            status(s.message); if (project === name) loadSetlist();
          } else status("Couldn't add it: " + s.message, true);
        }, failed);
      })();
    }, failed);
  }

  // Inspiration: Artist and Title autocomplete, then the exact track.
  var picked = null;
  function suggest(list, items, onPick) {
    list.innerHTML = "";
    titledFirst(items, function (it) { return it.text; }).slice(0, 12).forEach(function (it) {
      list.appendChild(el("div", {"class": "sugg", onmousedown: function (ev) { ev.preventDefault(); onPick(it); list.innerHTML = ""; }},
                          [it.track ? songLabel(it.text) : document.createTextNode(it.text)]));
    });
  }
  function onArtist() {
    var v = $("insp-artist").value.trim();
    debounce("a", function () {
      if (!v) { $("insp-artist-list").innerHTML = ""; return; }
      getJSON("/setlists/artists?" + q({q: v})).then(function (j) {
        suggest($("insp-artist-list"), (j.suggestions || []).map(function (a) { return {text: a}; }),
                function (it) { $("insp-artist").value = it.text; });
      }, function () {});
    });
  }
  function onTitle() {
    picked = null;
    var v = $("insp-title").value.trim();
    debounce("t", function () {
      if (!v) { $("insp-title-list").innerHTML = ""; return; }
      getJSON("/setlists/titles?" + q({q: v, artist: $("insp-artist").value.trim()})).then(function (j) {
        suggest($("insp-title-list"), (j.suggestions || []).map(function (t) { return {text: songName(t), track: t}; }),
                function (it) { picked = it.track; $("insp-title").value = it.track.title; $("insp-artist").value = it.track.artist || ""; });
      }, function () {});
    });
  }
  function addInspiration() {
    var artist = $("insp-artist").value.trim(), title = $("insp-title").value.trim();
    var go = picked ? Promise.resolve(picked) : getJSON("/setlists/titles?" + q({q: title, artist: artist})).then(function (j) {
      var exact = (j.suggestions || []).find(function (t) {
        return (t.title || "").toLowerCase() === title.toLowerCase() &&
               (!artist || (t.artist || "").toLowerCase() === artist.toLowerCase());
      });
      if (!exact) throw new Error("no exact match for that artist and title: pick one from the list");
      return exact;
    });
    status("Adding…");
    go.then(function (track) { return postJSON("/setlists/add-inspiration", {setlist: project, track: track}); })
      .then(function (j) { picked = null; $("insp-title").value = ""; added("“" + j.entry.name + "”")(); }, failed);
  }

  // Song sets: tracks matching a filter, then a new set or into an existing one.
  var found = [];
  function searchSet() {
    var c = {};
    ["artist", "genre", "year_min", "year_max", "duration_min", "duration_max"].forEach(function (k) {
      var v = $("ss-" + k).value.trim();
      if (v) c[k] = /min|max/.test(k) ? +v : v;
    });
    status("Searching the inspiration server…");
    postJSON("/setlists/search-filter", {criteria: c, all: $("ss-all").checked}).then(function (j) {
      found = titledFirst(j.tracks || [], songName);
      var box = $("ss-results");
      box.innerHTML = "";
      found.forEach(function (t, i) {
        box.appendChild(el("label", {"class": "small", style: "display:block"},
          [el("input", {type: "checkbox", checked: "checked", "data-i": String(i)}), " ",
           songLabel(songName(t), t.duration ? el("span", {"class": "muted", text: "  " + fmt(t.duration)}) : null)]));
      });
      status(found.length + " match" + (found.length === 1 ? "" : "es") + ".");
    }, function (e) { status("Search failed: " + e.message, true); });
  }
  function addSet() {
    var songs = Array.prototype.slice.call($("ss-results").querySelectorAll("input:checked")).map(function (x) { return found[+x.getAttribute("data-i")]; });
    var into = $("ss-target").value;
    status("Adding the song set…");
    postJSON("/setlists/add-song-set", {setlist: project, label: $("ss-label").value.trim(), songs: songs,
                                        into: into === "" ? null : +into})
      .then(added("the song set"), failed);
  }

  // By working title: a song that already has completed takes and a
  // working title, added as the same setlist entry it is elsewhere.
  function renderTitled() {
    var box = $("wt-list"), f = $("wt-filter").value.trim().toLowerCase();
    var have = {};
    ((setlist && setlist.tracks) || []).forEach(function (t) { have[t.name] = 1; });
    box.innerHTML = "";
    if (!titled.length) { box.appendChild(el("p", {"class": "muted small", text: "No song has both completed takes and a working title yet."})); return; }
    titled.filter(function (s) {
      return !f || s.working_title.toLowerCase().indexOf(f) >= 0 || s.name.toLowerCase().indexOf(f) >= 0;
    }).forEach(function (s) {
      var already = !!have[s.name];
      var label = el("label", {"class": "small", style: "display:block" + (already ? ";opacity:.5" : "")}, [
        el("input", {type: "checkbox", "data-name": s.name}), " ", el("b", {"class": "wt-name", text: s.working_title}),
        el("span", {"class": "muted", text: "  " + (s.name !== s.working_title ? s.name + " · " : "") +
          s.instruments.join(", ") + (already ? " · already in this setlist" : "")})]);
      if (already) label.querySelector("input").disabled = true;
      box.appendChild(label);
    });
  }
  function addTitled() {
    var names = Array.prototype.slice.call($("wt-list").querySelectorAll("input:checked")).map(function (x) { return x.getAttribute("data-name"); });
    if (!names.length) { status("Tick at least one song.", true); return; }
    if (!setlist) return;
    var have = {}, n = 0;
    setlist.tracks.forEach(function (t) { have[t.name] = 1; });
    names.forEach(function (name) {
      var s = titled.find(function (x) { return x.name === name; });
      if (s && !have[name]) { setlist.tracks.push(JSON.parse(JSON.stringify(s.entry))); have[name] = 1; n++; }
    });
    render(); renderTitled();
    save().then(function (ok) { if (ok && n) status("Added " + n + " song" + (n === 1 ? "" : "s") + "."); });
  }

  // --- wiring ---

  $("pj-project").addEventListener("change", function () { project = $("pj-project").value; openSongs = {}; loadSetlist(); });
  $("pj-new").addEventListener("click", newSetlist);
  $("pj-new2").addEventListener("click", newSetlist);
  $("pj-rename").addEventListener("click", renameSetlist);
  $("pj-delete").addEventListener("click", deleteSetlist);
  $("pj-mode").addEventListener("change", setPlayMode);
  $("pj-minutes").addEventListener("change", setPlayMode);
  $("pj-reload").addEventListener("click", function () { loadRequests(); loadData().then(loadSetlist); });
  $("add-file-go").addEventListener("click", addFile);
  $("add-yt-go").addEventListener("click", addYoutube);
  $("insp-artist").addEventListener("input", onArtist);
  $("insp-title").addEventListener("input", onTitle);
  ["insp-artist", "insp-title"].forEach(function (id) { $(id).addEventListener("blur", function () { setTimeout(function () { $(id + "-list").innerHTML = ""; }, 150); }); });
  $("insp-go").addEventListener("click", addInspiration);
  $("ss-search").addEventListener("click", searchSet);
  $("ss-go").addEventListener("click", addSet);
  $("wt-go").addEventListener("click", addTitled);
  $("wt-filter").addEventListener("input", renderTitled);
  Array.prototype.forEach.call(document.querySelectorAll(".tabs button"), function (b) {
    b.addEventListener("click", function () {
      Array.prototype.forEach.call(document.querySelectorAll(".tabs button"), function (x) { x.classList.toggle("on", x === b); });
      Array.prototype.forEach.call(document.querySelectorAll(".tab"), function (t) { t.style.display = t.id === b.getAttribute("data-tab") ? "" : "none"; });
      if (b.getAttribute("data-tab") === "t-wt") loadTitled();
    });
  });
  loadTitles();
  loadRequests();
  loadData();
})();
