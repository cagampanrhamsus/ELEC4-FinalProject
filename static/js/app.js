async function jsonFetch(url, options) {
  const response = await fetch(url, options);
  let data = {};
  try { data = await response.json(); } catch (_) {}
  if (!response.ok) throw new Error(data.error || "Request failed");
  return data;
}

document.addEventListener("DOMContentLoaded", () => {
  document.querySelectorAll(".household-qr").forEach((element) => {
    if (window.QRCode) new QRCode(element, { text: element.dataset.joinUrl, width: 112, height: 112 });
  });

  document.querySelectorAll(".copy-join-code").forEach((button) => {
    button.addEventListener("click", async () => {
      const code = document.getElementById(button.dataset.copyTarget)?.textContent.trim();
      if (!code) return;
      try {
        if (navigator.clipboard && window.isSecureContext) {
          await navigator.clipboard.writeText(code);
        } else {
          const input = document.createElement("textarea");
          input.value = code;
          input.style.position = "fixed";
          input.style.opacity = "0";
          document.body.appendChild(input);
          input.select();
          document.execCommand("copy");
          input.remove();
        }
        button.classList.add("copied");
        button.setAttribute("aria-label", "Joining code copied");
        button.title = "Copied!";
        window.setTimeout(() => {
          button.classList.remove("copied");
          button.setAttribute("aria-label", "Copy joining code");
          button.title = "Copy joining code";
        }, 1800);
      } catch (_) {
        button.title = "Could not copy code";
      }
    });
  });

  const password = document.getElementById("login-password");
  const passwordToggle = document.querySelector(".password-toggle");
  if (password && passwordToggle) {
    passwordToggle.addEventListener("click", () => {
      const showPassword = password.type === "password";
      password.type = showPassword ? "text" : "password";
      passwordToggle.setAttribute("aria-label", showPassword ? "Hide password" : "Show password");
      passwordToggle.setAttribute("aria-pressed", String(showPassword));
    });
  }

  const theme = document.getElementById("theme-toggle");
  if (theme) theme.addEventListener("click", () => document.body.classList.toggle("dark"));

  const weather = document.getElementById("weather-data");
  if (weather) {
    fetch("/api/weather").then(r => r.json()).then(data => {
      if (data.error) weather.innerHTML = `<strong>Unavailable</strong><small>${data.error}</small>`;
      else weather.innerHTML = `<strong>${data.temperature ?? "—"}°C</strong><small>${data.city} · Rain ${data.rain ?? 0} mm · ${data.source}</small>`;
    }).catch(() => weather.textContent = "Weather unavailable");
  }

  const chart = document.getElementById("usage-chart");
  if (chart) {
    fetch("/api/readings?limit=30").then(r => r.json()).then(rows => {
      const values = rows.slice(0, 12).reverse().map(r => Number(r.kwh_used || 0));
      const ctx = chart.getContext("2d");
      const w = chart.width = chart.offsetWidth;
      const h = chart.height;
      ctx.clearRect(0, 0, w, h);
      if (!values.length) return;
      const max = Math.max(...values, 1);
      ctx.beginPath();
      values.forEach((value, i) => {
        const x = 35 + i * ((w - 55) / Math.max(values.length - 1, 1));
        const y = h - 20 - (value / max) * (h - 45);
        i ? ctx.lineTo(x, y) : ctx.moveTo(x, y);
      });
      ctx.strokeStyle = "#375cf6"; ctx.lineWidth = 3; ctx.stroke();
    }).catch(() => {});
  }

  const form = document.getElementById("reading-form");
  if (form) {
    form.addEventListener("submit", async event => {
      event.preventDefault();
      const data = Object.fromEntries(new FormData(form));
      const message = document.getElementById("reading-message");
      try {
        await jsonFetch("/api/readings", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(data)});
        message.className = "alert success"; message.textContent = "Reading saved successfully.";
        form.reset(); loadReadings();
      } catch (error) {
        message.className = "alert"; message.textContent = error.message;
      }
    });
  }
  loadReadings();

  const pipelineButton = document.getElementById("run-pipeline");
  if (pipelineButton) pipelineButton.addEventListener("click", async () => {
    const box = document.getElementById("pipeline-result");
    box.innerHTML = '<article class="panel">Running pipeline…</article>';
    try {
      const result = await jsonFetch("/api/pipeline/run", {method:"POST"});
      box.innerHTML = `<article class="panel"><div class="pipeline-flow">${result.stages.map(s => `<div><b>${s.stage_name}</b><small>${s.records_in} in · ${s.records_out} out · ${s.errors} errors · ${s.runtime_ms} ms</small></div>`).join("")}</div></article>`;
    } catch (error) { box.innerHTML = `<div class="alert">${error.message}</div>`; }
  });

  async function loadReadings() {
    const body = document.getElementById("readings-body");
    if (!body) return;
    const canEdit = body.dataset.canEdit === "true";
    const canDelete = body.dataset.canDelete === "true";

    function showMessage(message, type) {
      const box = document.getElementById("reading-message");
      if (box) {
        box.className = `alert ${type}`;
        box.textContent = message;
      }
    }

    function createCell(text) {
      const cell = document.createElement("td");
      cell.textContent = text;
      return cell;
    }

    function createReadingRow(reading) {
      const row = document.createElement("tr");
      row.appendChild(createCell(reading.reading_date));
      row.appendChild(createCell(Number(reading.meter_reading).toFixed(2)));
      row.appendChild(createCell(Number(reading.kwh_used).toFixed(2)));
      row.appendChild(createCell(reading.notes || "—"));

      if (canEdit || canDelete) {
        const actions = document.createElement("td");
        if (canEdit) {
          const edit = document.createElement("button");
          edit.className = "btn small";
          edit.type = "button";
          edit.textContent = "Edit";
          edit.addEventListener("click", () => beginEdit(row, reading));
          actions.appendChild(edit);
        }
        if (canDelete) {
          const remove = document.createElement("button");
          remove.className = "btn small danger";
          remove.type = "button";
          remove.textContent = "Delete";
          remove.addEventListener("click", async () => {
            if (!window.confirm("Delete this meter reading?")) return;
            try {
              await jsonFetch(`/api/readings/${reading.id}`, {method:"DELETE"});
              showMessage("Reading deleted.", "success");
              loadReadings();
            } catch (error) {
              showMessage(error.message, "error");
            }
          });
          actions.appendChild(remove);
        }
        row.appendChild(actions);
      }
      return row;
    }

    function beginEdit(row, reading) {
      row.replaceChildren();
      const dateInput = document.createElement("input");
      dateInput.type = "date";
      dateInput.required = true;
      dateInput.value = reading.reading_date;
      dateInput.setAttribute("aria-label", "Reading date");
      const meterInput = document.createElement("input");
      meterInput.type = "number";
      meterInput.min = "0";
      meterInput.step = "0.01";
      meterInput.required = true;
      meterInput.value = reading.meter_reading;
      meterInput.setAttribute("aria-label", "Meter reading");
      const notesInput = document.createElement("input");
      notesInput.type = "text";
      notesInput.maxLength = 500;
      notesInput.value = reading.notes || "";
      notesInput.setAttribute("aria-label", "Reading notes");
      row.appendChild(createInputCell(dateInput));
      row.appendChild(createInputCell(meterInput));
      row.appendChild(createCell("Calculated from adjacent readings"));
      row.appendChild(createInputCell(notesInput));

      const actions = document.createElement("td");
      const save = document.createElement("button");
      save.className = "btn small primary";
      save.type = "button";
      save.textContent = "Save";
      save.addEventListener("click", async () => {
        if (!dateInput.reportValidity() || !meterInput.reportValidity()) return;
        try {
          await jsonFetch(`/api/readings/${reading.id}`, {
            method:"PUT",
            headers:{"Content-Type":"application/json"},
            body:JSON.stringify({
              reading_date:dateInput.value,
              meter_reading:Number(meterInput.value),
              notes:notesInput.value
            })
          });
          showMessage("Reading updated.", "success");
          loadReadings();
        } catch (error) {
          showMessage(error.message, "error");
        }
      });
      const cancel = document.createElement("button");
      cancel.className = "btn small";
      cancel.type = "button";
      cancel.textContent = "Cancel";
      cancel.addEventListener("click", loadReadings);
      actions.appendChild(save);
      actions.appendChild(cancel);
      row.appendChild(actions);
    }

    function createInputCell(input) {
      const cell = document.createElement("td");
      cell.appendChild(input);
      return cell;
    }

    try {
      const householdId = body.dataset.householdId;
      const householdQuery = householdId ? `&household_id=${encodeURIComponent(householdId)}` : "";
      const rows = await jsonFetch(`/api/readings?limit=20${householdQuery}`);
      if (!rows.length) {
        body.innerHTML = `<tr><td colspan="${canEdit || canDelete ? 5 : 4}">No meter readings have been submitted yet.</td></tr>`;
        return;
      }
      body.replaceChildren(...rows.map(createReadingRow));
    } catch (error) {
      const row = document.createElement("tr");
      const cell = document.createElement("td");
      cell.colSpan = canEdit || canDelete ? 5 : 4;
      cell.textContent = `Unable to load meter readings: ${error.message}`;
      row.appendChild(cell);
      body.replaceChildren(row);
    }
  }
});
