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

const modeConfig = {
  ask: {
    path: "/ask",
    parameter: "question",
    placeholder: "Ask a question about mathematics…"
  },
  socratic: {
    path: "/socratic/start",
    parameter: "statement",
    placeholder: "State the theorem or proof goal…"
  },
  formalize: {
    path: "/formalize/start",
    parameter: "statement",
    placeholder: "Describe the theorem to formalize…"
  }
};

function closeOverlays() {
  document.body.classList.remove("sidebar-is-open", "inspector-is-open");
  const inspector = document.querySelector(".sidebar-right");
  if (inspector) inspector.setAttribute("aria-hidden", "true");
}

function growTextarea(textarea) {
  if (!textarea || !textarea.matches("[data-autogrow]")) return;
  textarea.style.height = "auto";
  textarea.style.height = `${Math.min(textarea.scrollHeight, 192)}px`;
}

function initializeConversationUi(root) {
  (root || document).querySelectorAll("textarea[data-autogrow]").forEach(growTextarea);
}

document.addEventListener("DOMContentLoaded", () => {
  renderMath();
  initializeConversationUi();

  // HTMX 2.0.9 defaults [45].. to swap:false. Config + beforeSwap ensure error cards
  // (PaperRagError 422, unexpected 500, CSRF 403) still replace #main content.
  document.body.addEventListener("htmx:beforeSwap", (event) => {
    const detail = event.detail;
    if (!detail || !detail.xhr) return;
    const status = detail.xhr.status;
    if (status >= 400) {
      detail.shouldSwap = true;
      detail.isError = true;
    }
  });

  document.body.addEventListener("htmx:afterSwap", (event) => {
    renderMath();
    initializeConversationUi(event.detail ? event.detail.target : document);
    closeOverlays();
  });

  document.addEventListener("input", (event) => {
    if (event.target instanceof HTMLTextAreaElement) growTextarea(event.target);
  });

  document.addEventListener("change", (event) => {
    if (!(event.target instanceof Element)) return;
    const modeInput = event.target.closest('input[name="conversation_mode"]');
    if (!modeInput) return;
    const form = modeInput.closest("[data-mode-router]");
    const textarea = form ? form.querySelector("textarea") : null;
    const selected = modeConfig[modeInput.value];
    if (textarea && selected) textarea.placeholder = selected.placeholder;
  });

  document.addEventListener("submit", (event) => {
    if (!(event.target instanceof Element)) return;
    const form = event.target.closest("[data-mode-router]");
    if (!form) return;
    event.preventDefault();
    const textarea = form.querySelector("textarea");
    const checked = form.querySelector('input[name="conversation_mode"]:checked');
    const mode = checked ? checked.value : "ask";
    const selected = modeConfig[mode] || modeConfig.ask;
    const prompt = textarea ? textarea.value.trim() : "";
    if (!prompt) {
      if (textarea) textarea.focus();
      return;
    }
    const query = new URLSearchParams({ [selected.parameter]: prompt });
    window.location.assign(`${selected.path}?${query.toString()}`);
  });

  document.addEventListener("click", (event) => {
    if (!(event.target instanceof Element)) return;
    const openInspector = event.target.closest("[data-open-inspector]");
    const closeInspector = event.target.closest("[data-close-inspector]");
    const openSidebar = event.target.closest("[data-open-sidebar]");
    const closeSidebar = event.target.closest("[data-close-sidebar]");
    const closeAll = event.target.closest("[data-close-overlays]");
    const promptCard = event.target.closest("[data-prompt]");

    if (openInspector) {
      document.body.classList.add("inspector-is-open");
      const inspector = document.querySelector(".sidebar-right");
      if (inspector) inspector.setAttribute("aria-hidden", "false");
    } else if (openSidebar) {
      document.body.classList.add("sidebar-is-open");
    } else if (closeInspector || closeSidebar || closeAll) {
      closeOverlays();
    }

    if (promptCard) {
      const form = document.querySelector("[data-mode-router]");
      if (!form) return;
      const textarea = form.querySelector("textarea");
      const mode = promptCard.dataset.mode || "ask";
      const modeInput = form.querySelector(
        `input[name="conversation_mode"][value="${mode}"]`
      );
      if (modeInput) modeInput.checked = true;
      if (textarea) {
        textarea.value = promptCard.dataset.prompt || "";
        textarea.placeholder = (modeConfig[mode] || modeConfig.ask).placeholder;
        growTextarea(textarea);
        textarea.focus();
      }
    }
  });

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") closeOverlays();
    if (
      event.key === "Enter" &&
      !event.shiftKey &&
      event.target instanceof HTMLTextAreaElement &&
      event.target.closest(".chat-composer")
    ) {
      event.preventDefault();
      const form = event.target.closest("form");
      if (form) form.requestSubmit();
    }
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
