// paper-rag workbench — progressive enhancement only. Every form works without JS;
// this file adds drag & drop convenience to the sidebar PDF upload box and KaTeX auto-rendering.

function renderMath(element) {
  if (window.renderMathInElement) {
    window.renderMathInElement(element || document.body, {
      delimiters: [
        { left: "$$", right: "$$", display: true },
        { left: "$", right: "$", display: false },
        { left: "\\(", right: "\\)", display: false },
        { left: "\\[", right: "\\]", display: true }
      ],
      throwOnError: false
    });
  }
}

window.renderMath = renderMath;

document.addEventListener("DOMContentLoaded", () => {
  renderMath();

  document.body.addEventListener("htmx:afterSwap", () => {
    renderMath();
  });

  const zone = document.querySelector(".upload-dropzone");
  if (!zone) return;
  const input = zone.querySelector('input[type="file"]');
  if (!input) return;

  ["dragover", "dragenter"].forEach((eventName) =>
    zone.addEventListener(eventName, (event) => {
      event.preventDefault();
      zone.classList.add("drag-over");
    })
  );
  ["dragleave", "dragend"].forEach((eventName) =>
    zone.addEventListener(eventName, () => zone.classList.remove("drag-over"))
  );
  zone.addEventListener("drop", (event) => {
    event.preventDefault();
    zone.classList.remove("drag-over");
    const files = event.dataTransfer ? event.dataTransfer.files : null;
    if (files && files.length > 0) {
      input.files = files;
      zone.requestSubmit();
    }
  });
});
