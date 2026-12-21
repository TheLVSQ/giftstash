// Small progressive enhancements. Everything works without JS too.
document.addEventListener("DOMContentLoaded", () => {
  // Ask before destructive form posts: <form data-confirm="Delete this?">
  document.querySelectorAll("form[data-confirm]").forEach((form) => {
    form.addEventListener("submit", (e) => {
      if (!window.confirm(form.dataset.confirm)) e.preventDefault();
    });
  });

  // Ask before one button of a form: <button data-confirm-click="Sure?">
  document.querySelectorAll("button[data-confirm-click]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      if (!window.confirm(btn.dataset.confirmClick)) e.preventDefault();
    });
  });

  // A checkbox inside a <summary> also opens/closes its <details> (People: "group of givers").
  document.querySelectorAll("input[data-opens-details]").forEach((cb) => {
    cb.addEventListener("click", (e) => {
      e.stopPropagation();
      const d = cb.closest("details");
      if (d) setTimeout(() => { d.open = cb.checked; }, 0);
    });
  });

  // Filters that apply as soon as you change them.
  document.querySelectorAll("[data-autosubmit]").forEach((el) => {
    el.addEventListener("change", () => el.form && el.form.submit());
  });

  // Label picker: select all / none.
  const all = document.getElementById("select-all");
  if (all) {
    all.addEventListener("change", () => {
      document.querySelectorAll("input[name=gift]").forEach((cb) => { cb.checked = all.checked; });
    });
  }

  // Labels page: show how many gifts are ticked in the phone print bar.
  const count = document.getElementById("tick-count");
  const form = document.getElementById("print-form");
  if (count && form) {
    const update = () => {
      const n = form.querySelectorAll("input[name=gift]:checked").length;
      count.textContent = n ? `${n} gift${n === 1 ? "" : "s"} ticked` : "Tick the gifts to print";
    };
    form.addEventListener("change", update);
    update();
  }

  // Label sheet: copy the QR link or code for a printer's own app.
  // navigator.clipboard only exists on HTTPS (or localhost); fall back to a hidden textarea.
  const copyText = async (text) => {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
        return true;
      }
    } catch (e) { /* fall through */ }
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    ta.setSelectionRange(0, text.length);
    let ok = false;
    try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
    ta.remove();
    return ok;
  };
  const say = (btn, msg) => {
    const out = btn.parentElement.querySelector(".copied");
    if (out) { out.textContent = msg; setTimeout(() => { out.textContent = ""; }, 2500); }
  };
  document.querySelectorAll("[data-copy]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const ok = await copyText(btn.dataset.copy);
      say(btn, ok ? "Copied" : "Couldn't copy: press and hold the link above");
    });
  });

  // Share the label picture straight to another app (iPhone share sheet). HTTPS only.
  const probe = typeof File === "function" ? new File([""], "x.png", { type: "image/png" }) : null;
  if (probe && navigator.canShare && navigator.canShare({ files: [probe] })) {
    document.querySelectorAll("[data-share]").forEach((btn) => {
      btn.hidden = false;
      btn.addEventListener("click", async () => {
        try {
          const blob = await fetch(btn.dataset.share, { credentials: "same-origin" }).then((r) => r.blob());
          await navigator.share({ files: [new File([blob], btn.dataset.name, { type: "image/png" })] });
        } catch (e) {
          if (e && e.name !== "AbortError") say(btn, "Couldn't share: press and hold the picture instead");
        }
      });
    });
  }

  // Gift tags: shrink a long name until it fits its line (the server's guess is a starting size).
  document.querySelectorAll("[data-fit]").forEach((el) => {
    let size = parseFloat(el.style.fontSize);
    const unit = el.style.fontSize.replace(/[\d.]/g, "");
    const text = document.createRange();
    text.selectNodeContents(el);
    const room = () => {
      const cs = getComputedStyle(el);
      return el.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
    };
    for (let i = 0; i < 30 && text.getBoundingClientRect().width > room(); i++) {
      size *= 0.94;
      el.style.fontSize = `${size.toFixed(3)}${unit}`;
    }
  });
  // ...and keep "To" the biggest name on the tag.
  document.querySelectorAll(".tag").forEach((tag) => {
    const to = tag.querySelector(".to .name"), from = tag.querySelector(".from .name");
    if (!to || !from) return;
    const cap = parseFloat(to.style.fontSize) * 0.75;
    if (parseFloat(from.style.fontSize) > cap) from.style.fontSize = `${cap.toFixed(3)}${to.style.fontSize.replace(/[\d.]/g, "")}`;
  });

  // Print button on the label sheet.
  const printBtn = document.getElementById("print-now");
  if (printBtn) printBtn.addEventListener("click", () => window.print());
});
