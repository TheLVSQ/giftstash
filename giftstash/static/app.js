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

  // Label picker: select all / none.
  const all = document.getElementById("select-all");
  if (all) {
    all.addEventListener("change", () => {
      document.querySelectorAll("input[name=gift]").forEach((cb) => { cb.checked = all.checked; });
    });
  }

  // Print button on the label sheet.
  const printBtn = document.getElementById("print-now");
  if (printBtn) printBtn.addEventListener("click", () => window.print());
});
