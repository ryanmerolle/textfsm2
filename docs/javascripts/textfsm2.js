// Copy buttons on the homepage: <button data-tf-copy="command"> copies the command and
// announces it in the sibling .tf-copy-status for screen readers.
(() => {
  function enhanceCopyButtons(root = document) {
    root.querySelectorAll("[data-tf-copy]").forEach((button) => {
      if (button.dataset.tfReady === "true") return;
      button.dataset.tfReady = "true";
      const idleLabel = button.textContent;
      button.addEventListener("click", async () => {
        const text = button.dataset.tfCopy || "";
        const status = button.parentElement?.querySelector(".tf-copy-status");
        try {
          await navigator.clipboard.writeText(text);
          button.textContent = "Copied";
          if (status) status.textContent = `${text} copied to clipboard.`;
        } catch {
          if (status) status.textContent = `Copy failed. Select the command manually: ${text}`;
        }
        window.setTimeout(() => {
          button.textContent = idleLabel;
        }, 1800);
      });
    });
  }

  function init() {
    enhanceCopyButtons(document);
  }

  if (typeof document$ !== "undefined" && typeof document$.subscribe === "function") {
    document$.subscribe(init);
  } else if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init, { once: true });
  } else {
    init();
  }
})();
