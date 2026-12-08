// Confirmation dialogs and loading states. No external libraries.
(function () {
  var dlg = document.getElementById("confirm-dialog");
  document.addEventListener("submit", function (ev) {
    var f = ev.target;
    if (f.dataset.confirmed === "1") { return; }
    var msg = f.getAttribute("data-confirm");
    if (msg && dlg && dlg.showModal) {
      ev.preventDefault();
      dlg.querySelector("[data-msg]").textContent = msg;
      dlg.showModal();
      dlg.querySelector("[data-ok]").onclick = function () { dlg.close(); f.dataset.confirmed = "1"; f.requestSubmit(); };
      dlg.querySelector("[data-cancel]").onclick = function () { dlg.close(); };
      return;
    }
    var b = f.querySelector("button[type=submit],button:not([type])");
    if (b) { b.classList.add("loading"); b.setAttribute("aria-busy", "true"); setTimeout(function () { b.disabled = true; }, 0); }
  });
})();
