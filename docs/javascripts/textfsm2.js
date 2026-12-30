// Copy buttons on the homepage: <button data-tf-copy="command"> copies the command and
// announces it in the sibling .tf-copy-status for screen readers.
// Navbar menus (overrides/partials/tabs.html): the browser opens and closes these popovers
// by itself; this adds opening on hover, aria-expanded, closing when focus leaves, and
// positioning in browsers without CSS anchor positioning.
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

  // Matches the @supports in docs/stylesheets/extra.css
  const hasAnchorPositioning = CSS.supports("position-area", "block-end");

  function placeMenu(trigger, menu) {
    const tab = trigger.getBoundingClientRect();
    const left = Math.min(tab.left, window.innerWidth - menu.offsetWidth - 8);
    menu.style.top = `${Math.round(tab.bottom + 6)}px`;
    menu.style.left = `${Math.round(Math.max(8, left))}px`;
  }

  function enhanceTabMenus(root = document) {
    if (!Object.hasOwn(HTMLElement.prototype, "popover")) return;
    root.querySelectorAll(".tf-tab-dropdown").forEach((item) => {
      if (item.dataset.tfReady === "true") return;
      item.dataset.tfReady = "true";
      const trigger = item.querySelector(".tf-tab-trigger");
      const menu = item.querySelector(".tf-tab-menu");
      const isOpen = () => menu.matches(":popover-open");
      // Opened by the pointer passing over: leaving closes it, and a click keeps it open
      let hovering = false;

      trigger.setAttribute("aria-expanded", "false");
      menu.addEventListener("toggle", () => {
        trigger.setAttribute("aria-expanded", String(isOpen()));
        if (!isOpen()) hovering = false;
        else if (!hasAnchorPositioning) placeMenu(trigger, menu);
      });

      item.addEventListener("pointerenter", (event) => {
        if (event.pointerType === "touch" || isOpen()) return;
        hovering = true;
        menu.showPopover({ source: trigger });
      });
      item.addEventListener("pointerleave", () => {
        if (hovering && isOpen()) menu.hidePopover();
      });
      trigger.addEventListener("click", (event) => {
        if (!hovering) return;
        hovering = false;
        event.preventDefault();
      });

      item.addEventListener("focusout", (event) => {
        if (event.relatedTarget && !item.contains(event.relatedTarget) && isOpen()) {
          menu.hidePopover();
        }
      });
      // Instant navigation keeps the page, so a followed link has to close its menu
      menu.addEventListener("click", (event) => {
        if (event.target.closest("a") && isOpen()) menu.hidePopover();
      });
    });
  }

  function init() {
    enhanceCopyButtons(document);
    enhanceTabMenus(document);
  }

  if (typeof document$ !== "undefined" && typeof document$.subscribe === "function") {
    document$.subscribe(init);
  } else if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init, { once: true });
  } else {
    init();
  }
})();
