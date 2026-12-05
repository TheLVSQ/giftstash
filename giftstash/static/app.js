// Small progressive enhancements. Everything works without JS too.
document.addEventListener("DOMContentLoaded", () => {
  // Ask before destructive form posts: <form data-confirm="Delete this?">
  document.querySelectorAll("form[data-confirm]").forEach((form) => {
    form.addEventListener("submit", (e) => {
      if (!window.confirm(form.dataset.confirm)) e.preventDefault();
    });
  });

  // Filters that apply as soon as you change them.
  document.querySelectorAll("[data-autosubmit]").forEach((el) => {
    el.addEventListener("change", () => el.form && el.form.submit());
  });

  // Gift form: only show "store it where?" when there's no existing box.
  const boxSelect = document.querySelector("select[name=box_id]");
  const locField = document.getElementById("location-field");
  if (boxSelect && locField) {
    const sync = () => {
      const v = boxSelect.value;
      locField.hidden = !(v === "" || v === "new");
      const lbl = locField.querySelector("label");
      if (lbl) lbl.textContent = v === "new" ? "Where will the new box live?" : "Where is it stored?";
    };
    boxSelect.addEventListener("change", sync);
    sync();
  }

  // Label picker: select all / none.
  const all = document.getElementById("select-all");
  if (all) {
    all.addEventListener("change", () => {
      document.querySelectorAll("input[name=box]").forEach((cb) => { cb.checked = all.checked; });
    });
  }

  // Print button on the label sheet.
  const printBtn = document.getElementById("print-now");
  if (printBtn) printBtn.addEventListener("click", () => window.print());
});
