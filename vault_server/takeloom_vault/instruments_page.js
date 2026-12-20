// The Instruments page (web.py's instruments_page): the studio's instruments,
// added and edited here for every recording node (instruments.py).
(function () {
  const $ = (id) => document.getElementById(id);
  let data = null;
  let editing = null;  // the full_name being edited, or "" adding, or null

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  }

  async function call(path, body) {
    const r = await fetch(path, body === undefined ? {} : {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.error || `${r.status} ${r.statusText}`);
    return j;
  }

  function status(text, bad) {
    const el = $("in-status");
    el.textContent = text || "";
    el.style.color = bad ? "#c44f6d" : "";
  }

  function render() {
    const rows = data.instruments.map((i) => {
      const how = i.label === data.midi_label
        ? `MIDI: ${esc(i.midi_device)}${i.synth_voice ? ` · ${esc(i.synth_voice)}` : ""}`
        : esc((i.tuning || []).join(" ")) || "<span class='muted'>default</span>";
      return `<tr><td><b>${esc(i.full_name)}</b></td><td>${esc(i.label)}</td><td>${esc(i.musician) || "<span class='muted'>studio musician</span>"}</td>
        <td>${how}</td><td style="white-space:nowrap"><button data-edit="${esc(i.full_name)}">Edit</button>
        <button class="danger" data-del="${esc(i.full_name)}">Remove</button></td></tr>`;
    }).join("");
    $("in-table").innerHTML = data.instruments.length
      ? `<table><tr><th>Name</th><th>Type</th><th>Musician</th><th>Tuning / MIDI</th><th></th></tr>${rows}</table>`
      : "<p class='muted'>No instruments yet. The first recording node to connect gives its own; or add them here.</p>";
    const options = data.instruments.map((i) => `<option>${esc(i.full_name)}</option>`).join("");
    $("in-unlisted").innerHTML = data.unlisted.length ? `<h2>Recorded under other names</h2>
      <p class='muted small'>Sessions whose instrument isn't on the list above (named on a recording node before the
      list was the vault's, or renamed or removed since). Merging one into an instrument on the list makes its
      sessions say that instrument from now on: on their pages and in the credits.</p>
      <table><tr><th>Name</th><th>Type</th><th>Sessions</th><th>Merge into</th></tr>${data.unlisted.map((u) =>
        `<tr><td>${esc(u.full_name)}</td><td>${esc(u.label)}</td><td>${u.sessions}</td><td style="white-space:nowrap">
         <select data-from="${esc(u.full_name)}"><option value="">—</option>${options}</select>
         <button data-merge="${esc(u.full_name)}">Merge</button></td></tr>`).join("")}</table>` : "";
    renderForm();
  }

  function renderForm() {
    const form = $("in-form");
    if (editing === null) { form.innerHTML = "<button id='in-add' class='ok'>+ Add instrument</button>"; $("in-add").onclick = () => { editing = ""; renderForm(); }; return; }
    const i = data.instruments.find((x) => x.full_name === editing) || {label: data.labels[0], tuning: []};
    form.innerHTML = `<fieldset style="border:1px solid var(--line);border-radius:8px;padding:.8em 1em">
      <legend><b>${editing ? `Edit ${esc(editing)}` : "Add an instrument"}</b></legend>
      <p><label>Name (make and model)<br><input id="f-name" size="40" value="${esc(i.full_name || "")}" placeholder="e.g. Fender American Stratocaster"></label></p>
      <p><label>Type<br><select id="f-label">${data.labels.map((l) => `<option${l === i.label ? " selected" : ""}>${esc(l)}</option>`).join("")}</select></label>
        <span class="muted small">What its takes are filed under: instruments of one type share takes.</span></p>
      <p><label>Musician<br><input id="f-musician" size="30" value="${esc(i.musician || "")}" placeholder="the studio musician"></label></p>
      <p id="f-tuning-row"><label>Tuning, low to high<br><input id="f-tuning" size="30" value="${esc((i.tuning || []).join(" "))}" placeholder="e.g. E2 A2 D3 G3 B3 E4"></label>
        <span class="muted small">The tuner's notes; blank is the usual for its type.</span></p>
      <p id="f-midi-row"><label>MIDI device<br><input id="f-midi" size="30" value="${esc(i.midi_device || "")}" placeholder="what the computer calls it, e.g. QX25"></label>
        <label>Sound<br><select id="f-voice">${["", ...data.voices].map((v) => `<option value="${esc(v)}"${v === (i.synth_voice || "") ? " selected" : ""}>${v || "default"}</option>`).join("")}</select></label></p>
      <button id="f-save" class="ok">${editing ? "Save" : "Add"}</button> <button id="f-cancel">Cancel</button>
      ${editing ? "<p class='muted small'>Renaming it renames it in the sessions recorded on it too.</p>" : ""}
      </fieldset>`;
    const midi = () => { const m = $("f-label").value === data.midi_label; $("f-midi-row").style.display = m ? "" : "none"; $("f-tuning-row").style.display = m ? "none" : ""; };
    $("f-label").onchange = midi; midi();
    $("f-cancel").onclick = () => { editing = null; renderForm(); };
    $("f-save").onclick = async () => {
      const instrument = {full_name: $("f-name").value, label: $("f-label").value, musician: $("f-musician").value,
        tuning: $("f-tuning").value, midi_device: $("f-midi").value, synth_voice: $("f-voice").value};
      try {
        data = await call("/instruments/save", {original: editing, instrument});
        status(`Saved ${instrument.full_name.trim()}. Recording nodes pick it up as they next offer their instruments.`);
        editing = null; render();
      } catch (e) { status(e.message, true); }
    };
  }

  document.addEventListener("click", async (ev) => {
    const t = ev.target;
    if (t.dataset.edit !== undefined) { editing = t.dataset.edit; renderForm(); $("in-form").scrollIntoView({behavior: "smooth"}); }
    else if (t.dataset.del !== undefined) {
      if (!confirm(`Remove ${t.dataset.del}? Its sessions and takes stay; recording nodes stop offering it.`)) return;
      try { data = await call("/instruments/delete", {full_name: t.dataset.del}); status(`Removed ${t.dataset.del}.`); render(); }
      catch (e) { status(e.message, true); }
    } else if (t.dataset.merge !== undefined) {
      const into = document.querySelector(`select[data-from="${CSS.escape(t.dataset.merge)}"]`).value;
      if (!into) { status("Pick the instrument to merge it into.", true); return; }
      try { data = await call("/instruments/merge", {from: t.dataset.merge, into}); status(`Merged ${t.dataset.merge} into ${into}.`); render(); }
      catch (e) { status(e.message, true); }
    }
  });

  call("/instruments/data").then((d) => { data = d; render(); }).catch((e) => status(e.message, true));
})();
