/* hyperweb.js - 零依赖 HyperWeb 主题切换、控件绑定与轻量 Toast 工具 */
(function (global) {
  "use strict";

  const DEFAULT_KEY = "hyperweb-theme";

  function readSavedTheme(storageKey) {
    try {
      const saved = global.localStorage.getItem(storageKey);
      return saved === "dark" || saved === "light" ? saved : null;
    } catch (_) {
      return null;
    }
  }

  function getSystemTheme() {
    return global.matchMedia && global.matchMedia("(prefers-color-scheme: dark)").matches
      ? "dark"
      : "light";
  }

  function applyTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    return theme;
  }

  function initTheme(storageKey = DEFAULT_KEY) {
    const saved = readSavedTheme(storageKey);
    return applyTheme(saved || getSystemTheme());
  }

  function toggleTheme(storageKey = DEFAULT_KEY) {
    const current = document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "light";
    const next = current === "dark" ? "light" : "dark";
    applyTheme(next);
    try {
      global.localStorage.setItem(storageKey, next);
    } catch (_) {
      // 隐私模式或受限环境忽略存储失败
    }
    return next;
  }

  function bindSegmented(containerOrSelector, onChange) {
    const root =
      typeof containerOrSelector === "string"
        ? document.querySelector(containerOrSelector)
        : containerOrSelector;
    if (!root) return null;
    root.addEventListener("click", function (event) {
      const btn = event.target.closest(".hw-seg-btn");
      if (!btn || btn.disabled) return;
      root.querySelectorAll(".hw-seg-btn").forEach((item) => {
        const active = item === btn;
        item.classList.toggle("active", active);
        item.setAttribute("aria-pressed", String(active));
      });
      if (typeof onChange === "function") {
        onChange(btn, btn.textContent.trim());
      }
    });
    return root;
  }

  function isPopoverOpen(popover) {
    try {
      return popover.matches(":popover-open");
    } catch (_) {
      return popover.hasAttribute("open");
    }
  }

  /**
   * 绑定一个按钮触发的分组单选浮层：
   * - 每组由 [role="group"] 包裹，选项为 [role="menuitemradio"]；
   * - aria-checked 表达互斥选中，选择后关闭并把焦点还给触发按钮；
   * - 方向键、Home/End、Esc 与焦点离开浮层时关闭。
   */
  function bindRadioMenu(menuOrSelector, options = {}) {
    const root =
      typeof menuOrSelector === "string"
        ? document.querySelector(menuOrSelector)
        : menuOrSelector;
    if (!root) return null;

    const trigger =
      options.trigger
        ? typeof options.trigger === "string"
          ? document.querySelector(options.trigger)
          : options.trigger
        : root.id
          ? document.querySelector(
              '[popovertarget="' +
                (global.CSS && global.CSS.escape ? global.CSS.escape(root.id) : root.id) +
                '"]'
            )
          : null;

    const items = () =>
      Array.from(root.querySelectorAll('[role="menuitemradio"]:not([disabled])'));

    const close = () => {
      if (typeof root.hidePopover === "function") {
        try {
          root.hidePopover();
        } catch (_) {}
      } else {
        root.removeAttribute("open");
      }
    };

    const syncExpanded = () => {
      if (!trigger) return;
      trigger.setAttribute("aria-expanded", String(isPopoverOpen(root)));
    };

    if (trigger) {
      trigger.setAttribute("aria-haspopup", "menu");
      if (root.id) trigger.setAttribute("aria-controls", root.id);
      syncExpanded();
    }

    root.addEventListener("click", (event) => {
      const item = event.target.closest('[role="menuitemradio"]');
      if (!item || item.disabled || !root.contains(item)) return;
      const group = item.closest('[role="group"]') || root;
      let changed = false;
      group.querySelectorAll('[role="menuitemradio"]').forEach((candidate) => {
        const checked = candidate === item;
        if (candidate.getAttribute("aria-checked") !== String(checked)) changed = true;
        candidate.setAttribute("aria-checked", String(checked));
      });
      if (changed && typeof options.onChange === "function") {
        options.onChange(item, item.dataset.value || "", group);
      }
      close();
      if (trigger) trigger.focus();
    });

    root.addEventListener("keydown", (event) => {
      const list = items();
      if (list.length === 0) return;
      const current = list.indexOf(document.activeElement);
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        const delta = event.key === "ArrowDown" ? 1 : -1;
        const next =
          current < 0
            ? delta > 0
              ? 0
              : list.length - 1
            : (current + delta + list.length) % list.length;
        list[next].focus();
        return;
      }
      if (event.key === "Home" || event.key === "End") {
        event.preventDefault();
        list[event.key === "Home" ? 0 : list.length - 1].focus();
        return;
      }
      if (event.key === "Escape") {
        event.preventDefault();
        close();
        if (trigger) trigger.focus();
      }
    });

    root.addEventListener("toggle", () => {
      syncExpanded();
      if (!isPopoverOpen(root)) return;
      const selected = root.querySelector(
        '[role="menuitemradio"][aria-checked="true"]:not([disabled])'
      );
      const target = selected || items()[0];
      if (target) global.setTimeout(() => {
        if (isPopoverOpen(root)) target.focus();
      }, 0);
    });

    // 焦点离开浮层后关闭；选择项/点击外部本身也走宿主 light-dismiss。
    root.addEventListener("focusout", (event) => {
      const next = event.relatedTarget;
      if (next && !root.contains(next)) close();
    });

    return root;
  }

  function toast(message, durationMs = 2600) {
    let stack = document.querySelector(".hw-toast-stack");
    if (!stack) {
      stack = document.createElement("div");
      stack.className = "hw-toast-stack";
      stack.setAttribute("aria-live", "polite");
      document.body.appendChild(stack);
    }
    const item = document.createElement("div");
    item.className = "hw-toast";
    item.textContent = String(message || "");
    stack.appendChild(item);
    global.setTimeout(() => item.remove(), durationMs);
    return item;
  }

  global.HyperWeb = { initTheme, toggleTheme, bindSegmented, bindRadioMenu, toast };
})(window);
