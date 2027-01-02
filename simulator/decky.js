import {
  GAMEPAD_BUTTON,
  EFOCUS_SOURCE,
  NAV_ENTRY_POSITION,
  BUTTON_TO_GAMEPAD,
  compositionEffect,
  findDropdownOption,
  resolveSliderNotches,
} from "/ui-model.js";

// The compiled plugin resolves these globals when its ES module is imported.
const h = React.createElement;
const jsx = (type, props, key) => h(type, key === undefined ? props : { ...props, key });
window.SP_REACT = React;
window.SP_REACTDOM = ReactDOM;
window.SP_JSX = { jsx, jsxs: jsx, Fragment: React.Fragment };

function renderLabelBlock(label, description) {
  if (!label && !description) return null;
  return h("span", { className: "field-meta" },
    label && h("span", { className: "field-label" }, label),
    description && h("small", { className: "field-description" }, description)
  );
}

function Field({ label, description, control, layout = "inline", bottomSeparator = "standard", className, onClick, disabled }) {
  return h("div", {
    className: ["field", "deck-field", className].filter(Boolean).join(" "),
    "data-layout": layout,
    "data-bottom-separator": bottomSeparator,
    "data-disabled": disabled ? "true" : undefined,
    onClick,
  }, renderLabelBlock(label, description), control);
}

function renderButtonContent({ children, icon, description, label }) {
  return h(React.Fragment, null,
    icon && h("span", { className: "deck-button-icon", "aria-hidden": "true" }, icon),
    h("span", { className: "deck-button-body" },
      label && h("span", { className: "deck-button-label" }, label),
      children,
      description && h("small", { className: "field-description" }, description)
    )
  );
}

function DialogButton({ children, onClick, disabled, style, className, noFocusRing, ...rest }) {
  return h("button", {
    ...rest,
    type: "button",
    className: ["deck-button", "deck-dialog-button", noFocusRing && "no-focus-ring", className].filter(Boolean).join(" "),
    onClick,
    disabled,
    style,
  }, children);
}

function ButtonItem({
  children,
  label,
  description,
  icon,
  layout = "inline",
  bottomSeparator = "standard",
  onClick,
  disabled,
  tooltip,
  style,
  className,
  ...rest
}) {
  return h("button", {
    ...rest,
    type: "button",
    className: ["deck-button", "deck-button-item", className].filter(Boolean).join(" "),
    "data-layout": layout,
    "data-bottom-separator": bottomSeparator,
    title: tooltip,
    onClick,
    disabled,
    style,
  }, renderButtonContent({ children, icon, description, label }));
}

const Focusable = React.forwardRef(function Focusable(props, ref) {
  const {
    children,
    style,
    className,
    focusClassName,
    focusWithinClassName,
    noFocusRing,
    preferredFocus,
    "flow-children": flowChildren,
    onButtonDown,
    onButtonUp,
    onOKButton,
    onCancelButton,
    onSecondaryButton,
    onOptionsButton,
    onGamepadDirection,
    onGamepadFocus,
    onGamepadBlur,
    onMenuButton,
    onActivate,
    onCancel,
    ...rest
  } = props;

  const localRef = React.useRef(null);
  const setRef = React.useCallback(node => {
    localRef.current = node;
    if (typeof ref === "function") ref(node);
    else if (ref) ref.current = node;
  }, [ref]);

  const handlersRef = React.useRef({});
  handlersRef.current = {
    onButtonDown,
    onButtonUp,
    onOKButton,
    onCancelButton,
    onSecondaryButton,
    onOptionsButton,
    onGamepadDirection,
    onGamepadFocus,
    onGamepadBlur,
    onMenuButton,
    onActivate,
    onCancel,
  };

  React.useEffect(() => {
    const node = localRef.current;
    if (!node) return;

    const handleDown = evt => {
      const cb = handlersRef.current;
      cb.onButtonDown?.(evt);
      if (evt.cancelBubble) return;
      const btn = evt.detail?.button;
      if (btn === GAMEPAD_BUTTON.OK) cb.onOKButton?.(evt);
      else if (btn === GAMEPAD_BUTTON.CANCEL) cb.onCancelButton?.(evt);
      else if (btn === GAMEPAD_BUTTON.SECONDARY) cb.onSecondaryButton?.(evt);
      else if (btn === GAMEPAD_BUTTON.OPTIONS) cb.onOptionsButton?.(evt);
      else if (btn === GAMEPAD_BUTTON.STEAM_GUIDE) cb.onMenuButton?.(evt);
      else if (
        btn === GAMEPAD_BUTTON.DIR_UP ||
        btn === GAMEPAD_BUTTON.DIR_DOWN ||
        btn === GAMEPAD_BUTTON.DIR_LEFT ||
        btn === GAMEPAD_BUTTON.DIR_RIGHT
      ) {
        cb.onGamepadDirection?.(evt);
      }
    };
    const handleUp = evt => handlersRef.current.onButtonUp?.(evt);
    const handleCancel = evt => handlersRef.current.onCancelButton?.(evt) ?? handlersRef.current.onCancel?.(evt);
    const handleActivate = evt => handlersRef.current.onActivate?.(evt);
    const handleFocus = evt => handlersRef.current.onGamepadFocus?.(evt);
    const handleBlur = evt => handlersRef.current.onGamepadBlur?.(evt);

    node.addEventListener("decky-button-down", handleDown);
    node.addEventListener("decky-button-up", handleUp);
    node.addEventListener("decky-cancel", handleCancel);
    node.addEventListener("decky-activate", handleActivate);
    node.addEventListener("focus", handleFocus);
    node.addEventListener("blur", handleBlur);
    return () => {
      node.removeEventListener("decky-button-down", handleDown);
      node.removeEventListener("decky-button-up", handleUp);
      node.removeEventListener("decky-cancel", handleCancel);
      node.removeEventListener("decky-activate", handleActivate);
      node.removeEventListener("focus", handleFocus);
      node.removeEventListener("blur", handleBlur);
    };
  }, []);

  const wantsTabStop = Boolean(
    preferredFocus || onButtonDown || onButtonUp || onCancelButton || onOKButton || onActivate
  );

  return h("div", {
    ...rest,
    ref: setRef,
    tabIndex: rest.tabIndex !== undefined ? rest.tabIndex : wantsTabStop ? 0 : undefined,
    "data-focusable": "true",
    "data-flow-children": flowChildren || undefined,
    "data-preferred-focus": preferredFocus ? "true" : undefined,
    "data-focus-class": focusClassName || undefined,
    "data-focus-within-class": focusWithinClassName || undefined,
    className: ["deck-focusable", noFocusRing && "no-focus-ring", className].filter(Boolean).join(" "),
    style,
  }, children);
});

export function installLoader({ call, ownerChanged, trace }) {
  const QuickAccess = React.createContext(false);
  const components = new Map();
  const routes = new Map();
  const listeners = new Map();
  let activeRoute = null;
  let activeMenu = null;
  let nextMenuId = 0;

  const stats = {
    modalButtonDown: 0,
    modalButtonUp: 0,
    dropdownOpens: 0,
    dropdownCancels: 0,
  };

  const globalRoot = ReactDOM.createRoot(document.querySelector("#globals"));
  const routeContainer = document.querySelector("#route-view");
  const routeRoot = routeContainer ? ReactDOM.createRoot(routeContainer) : null;

  const renderGlobals = () => globalRoot.render(Array.from(components, ([key, component]) => h(component, { key })));
  const renderRoute = () => {
    if (!routeContainer || !routeRoot) return;
    const entry = activeRoute ? routes.get(activeRoute) : null;
    routeContainer.hidden = !entry;
    routeRoot.render(entry ? h(entry.component, entry.props || {}) : null);
    ownerChanged();
  };

  const eventSource = new EventSource("/events");
  eventSource.onmessage = event => {
    try {
      const { event: name, args } = JSON.parse(event.data);
      trace("Event · " + name);
      for (const cb of listeners.get(name) || []) {
        try { cb(...(args || [])); } catch (err) { trace("Listener error · " + err.message); }
      }
    } catch {}
  };

  const dialogs = [];
  let toastTimer;
  const requests = new Map();
  function compose() {
    const level = Math.max(0, ...requests.values());
    const effect = compositionEffect(level);
    const globals = document.querySelector("#globals");
    globals.style.visibility = effect.visible ? "visible" : "hidden";
    globals.dataset.compositionLevel = String(effect.level);
    globals.dataset.compositionName = effect.name;
    globals.style.pointerEvents = effect.blocksGameInput ? "auto" : "none";
    trace("Composition · " + effect.name);
  }
  // Plugins may discover the Steam hook by these three method names in its function body.
  function AddMinimumCompositionStateRequest(level) {
    const id = Symbol();
    requests.set(id, level);
    compose();
    return id;
  }
  function ChangeMinimumCompositionStateRequest(id, level) {
    if (requests.get(id) !== level) { requests.set(id, level); compose(); }
  }
  function RemoveMinimumCompositionStateRequest(id) {
    requests.delete(id);
    compose();
  }
  function useComposition(level) {
    const id = React.useRef(null);
    React.useLayoutEffect(() => {
      id.current = AddMinimumCompositionStateRequest(level);
      return () => RemoveMinimumCompositionStateRequest(id.current);
    }, []);
    React.useLayoutEffect(() => ChangeMinimumCompositionStateRequest(id.current, level), [level]);
  }
  compose();

  function closeDropdownMenu(cancelled = false) {
    if (!activeMenu) return;
    const closing = activeMenu;
    activeMenu = null;
    if (cancelled) stats.dropdownCancels++;
    closing.close(cancelled);
    ownerChanged();
  }

  function showModal(element, _window, options = {}) {
    closeDropdownMenu(true);
    const dialog = document.createElement("dialog");
    dialog.className = "deck-modal-dialog";
    dialog.setAttribute("aria-label", options.strTitle || "Plugin dialog");
    if (options.bHideActionIcons) dialog.dataset.hideActionIcons = "true";
    if (options.bNeverPopOut) dialog.dataset.neverPopOut = "true";
    document.body.append(dialog);
    const root = ReactDOM.createRoot(dialog);
    let closed = false;
    let resolveClosed;
    const ClosedPromise = new Promise(resolve => { resolveClosed = resolve; });

    function Close() {
      if (closed || !dialog.open) return;
      closed = true;
      dialog.close();
      const idx = dialogs.indexOf(handle);
      if (idx !== -1) dialogs.splice(idx, 1);
      queueMicrotask(() => { root.unmount(); dialog.remove(); });
      options.fnOnClose?.();
      resolveClosed();
      ownerChanged();
    }

    function Update(nextElement) {
      if (closed) return;
      root.render(React.cloneElement(nextElement, { closeModal: Close }));
    }

    const handle = { Close, ClosedPromise, Update };
    dialogs.push(handle);
    dialog.oncancel = event => {
      event.preventDefault();
      const cancel = dialog.querySelector("[data-modal-root]");
      if (cancel) cancel.dispatchEvent(new CustomEvent("decky-cancel", { bubbles: true, cancelable: true }));
      else Close();
    };
    dialog.addEventListener("click", event => {
      if (event.target !== dialog) return;
      const modalRoot = dialog.querySelector("[data-modal-root]");
      if (modalRoot?.dataset.disableBackgroundDismiss === "true") return;
      if (modalRoot) modalRoot.dispatchEvent(new CustomEvent("decky-cancel", { bubbles: true, cancelable: true }));
      else Close();
    });
    root.render(React.cloneElement(element, { closeModal: Close }));
    dialog.showModal();
    ownerChanged();
    return handle;
  }

  function ModalRoot({
    onCancel,
    closeModal,
    bAllowFullSize,
    bDestructiveWarning,
    bDisableBackgroundDismiss,
    bHideCloseIcon,
    className,
    modalClassName,
    children,
  }) {
    const node = React.useRef(null);
    React.useEffect(() => {
      const root = node.current;
      if (!root) return;
      const cancelHandler = () => {
        if (onCancel) onCancel();
        else closeModal?.();
      };
      root.addEventListener("decky-cancel", cancelHandler);
      return () => root.removeEventListener("decky-cancel", cancelHandler);
    }, [onCancel, closeModal]);

    React.useLayoutEffect(() => {
      const root = node.current;
      if (!root) return;
      const preferred = root.querySelector('[data-preferred-focus="true"]');
      if (preferred && typeof preferred.focus === "function") {
        preferred.focus({ preventScroll: true });
      }
    }, []);

    return h("div", {
      ref: node,
      className: ["deck-modal-root", modalClassName, className].filter(Boolean).join(" "),
      "data-modal-root": "true",
      "data-allow-full-size": bAllowFullSize ? "true" : undefined,
      "data-destructive-warning": bDestructiveWarning ? "true" : undefined,
      "data-disable-background-dismiss": bDisableBackgroundDismiss ? "true" : undefined,
      "data-hide-close-icon": bHideCloseIcon ? "true" : undefined,
    },
      !bHideCloseIcon && closeModal && h("button", {
        type: "button",
        className: "deck-modal-close",
        "aria-label": "Close modal",
        onClick: () => (onCancel ? onCancel() : closeModal()),
      }, "×"),
      children
    );
  }

  function ConfirmModal({
    strTitle,
    strDescription,
    strOKButtonText = "Confirm",
    strCancelButtonText = "Cancel",
    onOK,
    onCancel,
    closeModal,
    bOKDisabled,
    bCancelDisabled,
  }) {
    return h(ModalRoot, { onCancel: () => { onCancel?.(); closeModal?.(); }, closeModal },
      h("div", { className: "confirm-modal" },
        strTitle && h("h3", null, strTitle),
        strDescription && h("p", null, strDescription),
        h("div", { className: "confirm-actions" },
          DialogButton({ disabled: bCancelDisabled, children: strCancelButtonText, onClick: () => { onCancel?.(); closeModal?.(); } }),
          DialogButton({ disabled: bOKDisabled, children: strOKButtonText, onClick: () => { onOK?.(); closeModal?.(); } })
        )
      )
    );
  }

  function DropdownItem({
    label,
    description,
    rgOptions = [],
    selectedOption,
    onChange,
    disabled,
    strDefaultLabel = "Select…",
    menuLabel,
    bottomSeparator = "standard",
  }) {
    const [open, setOpen] = React.useState(false);
    const triggerRef = React.useRef(null);
    const menuRef = React.useRef(null);
    const menuId = React.useMemo(() => `deck-dropdown-${++nextMenuId}`, []);
    const selected = findDropdownOption(rgOptions, selectedOption);

    const close = React.useCallback((restoreFocus = true) => {
      setOpen(false);
      if (restoreFocus) {
        queueMicrotask(() => triggerRef.current?.focus?.({ preventScroll: true }));
      }
    }, []);

    React.useEffect(() => {
      if (!open) return;
      stats.dropdownOpens++;
      activeMenu = {
        id: menuId,
        element: () => menuRef.current,
        close: () => close(true),
      };
      ownerChanged();
      const focusTarget =
        menuRef.current?.querySelector('[aria-selected="true"]:not(:disabled)') ||
        menuRef.current?.querySelector('[role="option"]:not(:disabled)');
      focusTarget?.focus?.({ preventScroll: true });
      return () => {
        if (activeMenu?.id === menuId) {
          activeMenu = null;
          ownerChanged();
        }
      };
    }, [open, menuId, close]);

    const renderOptions = (options, keyPrefix = "") => options.map((opt, idx) => {
      const key = `${keyPrefix}${idx}`;
      if (Array.isArray(opt.options)) {
        return h("div", { key, className: "deck-dropdown-group", role: "group", "aria-label": String(opt.label ?? "") },
          h("div", { className: "deck-dropdown-group-label" }, opt.label),
          renderOptions(opt.options, `${key}-`)
        );
      }
      const isSelected = opt.data === selectedOption;
      return h("button", {
        key,
        type: "button",
        role: "option",
        "aria-selected": isSelected ? "true" : "false",
        className: ["deck-dropdown-option", isSelected && "selected"].filter(Boolean).join(" "),
        onClick: () => {
          onChange?.(opt);
          close(true);
        },
      },
        h("span", { className: "deck-dropdown-option-label" }, opt.label),
        isSelected && h("span", { "aria-hidden": "true" }, "✓")
      );
    });

    const popup = open && ReactDOM.createPortal(
      h("div", {
        className: "deck-dropdown-backdrop",
        onClick: e => { if (e.target === e.currentTarget) closeDropdownMenu(true); },
      },
        h("div", {
          ref: menuRef,
          id: menuId,
          role: "listbox",
          "aria-label": menuLabel || (typeof label === "string" ? label : "Options"),
          className: "deck-dropdown-menu",
        },
          (menuLabel || label) && h("div", { className: "deck-dropdown-menu-header" }, menuLabel || label),
          h("div", { className: "deck-dropdown-menu-list" }, renderOptions(rgOptions))
        )
      ),
      document.body
    );

    const trigger = h("button", {
      ref: triggerRef,
      type: "button",
      className: "deck-button deck-dropdown-trigger",
      disabled,
      "aria-haspopup": "listbox",
      "aria-expanded": open ? "true" : "false",
      "aria-controls": open ? menuId : undefined,
      "data-dropdown-label": typeof label === "string" ? label : undefined,
      onClick: () => { if (!disabled) setOpen(prev => !prev); },
    },
      h("span", { className: "deck-dropdown-value" }, selected ? selected.label : strDefaultLabel),
      h("span", { className: "deck-dropdown-chevron", "aria-hidden": "true" }, "▾")
    );

    return h(React.Fragment, null,
      h(Field, { label, description, control: trigger, layout: "below", bottomSeparator, disabled }),
      popup
    );
  }

  function SliderField({
    label,
    description,
    value = 0,
    min = 0,
    max = 100,
    step = 1,
    notchCount,
    notchLabels,
    notchTicksVisible = true,
    showValue = false,
    valueSuffix = "",
    disabled,
    bottomSeparator = "standard",
    className,
    onChange,
  }) {
    const { pct, notches } = resolveSliderNotches({ min, max, value, notchCount, notchLabels });
    const control = h("div", { className: "deck-slider" },
      h("div", { className: "deck-slider-row" },
        h("input", {
          type: "range",
          value,
          min,
          max,
          step,
          disabled,
          style: { "--slider-pct": `${pct}%` },
          onChange: e => onChange?.(Number(e.target.value)),
        }),
        showValue && h("output", { className: "deck-slider-value" }, `${value}${valueSuffix}`)
      ),
      notches.length > 0 && h("div", { className: "deck-slider-notches", "data-notch-count": notches.length },
        notchTicksVisible && h("div", { className: "deck-slider-ticks", "aria-hidden": "true" },
          notches.map(n => h("span", { key: n.index, className: "deck-slider-tick", style: { left: `${n.pct}%` } }))
        ),
        notches.some(n => n.label !== null) && h("div", { className: "deck-slider-labels" },
          notches.filter(n => n.label !== null).map(n =>
            h("span", { key: n.index, className: "deck-slider-notch-label", style: { left: `${n.pct}%` } }, n.label)
          )
        )
      )
    );
    return h(Field, { label, description, control, layout: "below", bottomSeparator, className, disabled });
  }

  function Tabs({ activeTab, onShowTab, tabs = [] }) {
    const current = tabs.find(t => t.id === activeTab) || tabs[0];
    return h("div", { className: "deck-tabs" },
      h("div", { className: "deck-tab-bar", "data-flow-children": "horizontal" },
        tabs.map(t => DialogButton({
          key: t.id,
          className: t.id === current?.id ? "active" : "",
          onClick: () => onShowTab?.(t.id),
          children: t.title,
        }))
      ),
      h("div", { className: "deck-tab-content" }, current?.content)
    );
  }

  const Navigation = {
    Navigate(path) {
      trace("Navigate · " + path);
      activeRoute = routes.has(path) ? path : null;
      renderRoute();
    },
    NavigateBack() {
      if (activeRoute) { activeRoute = null; renderRoute(); }
    },
    CloseSideMenus() {
      window.session?.closeQam?.();
    },
  };

  const Router = {
    MainRunningApp: null,
    WindowStore: {
      GamepadUIMainWindowInstance: window,
      SteamUIWindows: [window],
    },
    ...Navigation,
  };

  window.SteamClient = window.SteamClient || {
    Apps: {
      RegisterForAppLifetimeNotifications: () => ({ unregister() {} }),
      GetLaunchOptionsForApp: async () => [],
    },
    GameSessions: {
      RegisterForAppLifetimeNotifications: () => ({ unregister() {} }),
    },
    System: {
      GetSystemInfo: async () => ({ sOSName: "SteamOS Simulator", sHostname: "deck-sim" }),
    },
    Input: {
      RegisterForControllerInputMessages: () => ({ unregister() {} }),
    },
  };

  window.DFL = {
    staticClasses: { Title: "plugin-title" },
    GamepadButton: GAMEPAD_BUTTON,
    EFocusSource: EFOCUS_SOURCE,
    NavEntryPositionPreferences: NAV_ENTRY_POSITION,
    PanelSection: ({ title, spinner, children }) =>
      h("section", { className: "deck-panel-section" },
        (title || spinner) && h("h2", { className: "deck-panel-title" },
          title,
          spinner && h("span", { className: "spinner", "aria-label": "Loading" }, "⏳")
        ),
        children
      ),
    PanelSectionRow: ({ children }) => h("div", { className: "row deck-panel-row" }, children),
    ButtonItem,
    DialogButton,
    Focusable,
    TextField: ({
      label,
      description,
      value,
      onChange,
      onBlur,
      placeholder,
      disabled,
      bIsPassword,
      mustBeURL,
      mustBeNumeric,
      mustBeEmail,
      bShowClearAction,
      bAlwaysShowClearAction,
      inlineControls,
      tooltip,
    }) => {
      const inputType = bIsPassword ? "password" : mustBeURL ? "url" : mustBeNumeric ? "number" : mustBeEmail ? "email" : "text";
      const showClear = !disabled && (bAlwaysShowClearAction || (bShowClearAction && Boolean(value)));
      const input = h("input", {
        type: inputType,
        value,
        onChange,
        onBlur,
        placeholder,
        disabled,
        title: tooltip,
        className: "deck-text-input",
      });
      const control = (showClear || inlineControls)
        ? h("div", { className: "deck-text-field-row" },
            input,
            showClear && h("button", {
              type: "button",
              className: "deck-button deck-text-clear",
              "aria-label": "Clear",
              onClick: () => onChange?.({ target: { value: "" } }),
            }, "×"),
            inlineControls
          )
        : input;
      return h(Field, { label, description, control, layout: "below", disabled });
    },
    ToggleField: ({ label, description, checked, onChange, disabled, highlightOnFocus, bottomSeparator = "standard" }) =>
      h("label", {
        className: ["field", "deck-field", "deck-toggle-field", highlightOnFocus && "highlight-on-focus"].filter(Boolean).join(" "),
        "data-layout": "inline",
        "data-bottom-separator": bottomSeparator,
        "data-disabled": disabled ? "true" : undefined,
      },
        renderLabelBlock(label, description),
        h("span", { className: "deck-toggle-wrap" },
          h("input", {
            type: "checkbox",
            role: "switch",
            className: "deck-toggle",
            checked: Boolean(checked),
            disabled,
            onChange: e => onChange?.(e.target.checked),
          })
        )
      ),
    SliderField,
    DropdownItem,
    ProgressBarWithInfo: ({ nProgress = 0, sOperationText }) =>
      h("div", { className: "progress-wrap" }, sOperationText && h("small", null, sOperationText), h("progress", { max: 100, value: nProgress })),
    ProgressBar: ({ nProgress = 0 }) => h("progress", { max: 100, value: nProgress }),
    Spinner: () => h("span", { className: "spinner", "aria-label": "Loading" }, "⏳"),
    Marquee: ({ children }) => h("span", { className: "marquee" }, children),
    Tabs,
    ConfirmModal,
    Navigation,
    Router,
    findSP: () => window,
    findModuleChild: discover => discover({ useComposition }),
    showModal,
    ModalRoot,
  };

  window.__DECKY_SECRET_INTERNALS_DO_NOT_USE_OR_YOU_WILL_BE_FIRED_deckyLoaderAPIInit = {
    connect(version, name) {
      if (version !== 2) throw new Error("Unsupported Decky API version " + version);
      trace("Loader · connect " + name + " (API v" + version + ")");
      return {
        _version: version,
        useQuickAccessVisible: () => React.useContext(QuickAccess),
        call,
        callable: method => (...args) => call(method, ...args),
        addEventListener(event, listener) {
          if (!listeners.has(event)) listeners.set(event, new Set());
          listeners.get(event).add(listener);
          return listener;
        },
        removeEventListener(event, listener) {
          listeners.get(event)?.delete(listener);
        },
        routerHook: {
          addGlobalComponent(key, component) { components.set(key, component); renderGlobals(); },
          removeGlobalComponent(key) { components.delete(key); renderGlobals(); },
          addRoute(path, component, props) { routes.set(path, { component, props }); renderRoute(); },
          removeRoute(path) { routes.delete(path); if (activeRoute === path) { activeRoute = null; } renderRoute(); },
        },
        toaster: {
          toast({ title, body, duration }) {
            const toast = document.querySelector("#toast");
            toast.textContent = [title, body].filter(Boolean).join("\n");
            clearTimeout(toastTimer);
            toastTimer = setTimeout(() => { toast.textContent = ""; }, duration ?? 3500);
          },
        },
        openFilePicker: () => new Promise((resolve, reject) => {
          const input = document.createElement("input");
          input.type = "file";
          input.onchange = () => {
            const file = input.files?.[0];
            if (!file) return reject(new Error("Cancelled"));
            resolve({ path: file.name, realpath: file.name, file });
          };
          input.click();
        }),
      };
    },
  };

  function dispatchModalButton(buttonName, down, repeat = false) {
    const code = BUTTON_TO_GAMEPAD[buttonName];
    if (code === undefined) return false;
    const dialog = document.querySelector("dialog[open]");
    if (!dialog) return false;
    const target =
      (dialog.contains(document.activeElement) && document.activeElement) ||
      dialog.querySelector('[data-preferred-focus="true"]') ||
      dialog.querySelector("[data-focusable]") ||
      dialog.querySelector("[data-modal-root]") ||
      dialog;
    const eventName = down ? "decky-button-down" : "decky-button-up";
    if (down) stats.modalButtonDown++;
    else stats.modalButtonUp++;
    target.dispatchEvent(new CustomEvent(eventName, {
      bubbles: true,
      cancelable: true,
      detail: {
        button: code,
        is_repeat: repeat,
        source: EFOCUS_SOURCE.GAMEPAD,
      },
    }));
    return true;
  }

  return {
    QuickAccessProvider: QuickAccess.Provider,
    modalOpen: () => dialogs.length > 0,
    menuOpen: () => Boolean(activeMenu),
    menuElement: () => activeMenu?.element?.() ?? null,
    closeMenu: (cancelled = true) => closeDropdownMenu(cancelled),
    routeOpen: () => Boolean(activeRoute && routes.has(activeRoute)),
    closeRoute: () => Navigation.NavigateBack(),
    dispatchModalButton,
    setRunningApp: app => { Router.MainRunningApp = app || null; },
    getRunningApp: () => Router.MainRunningApp,
    stats: () => ({ ...stats, runningApp: Router.MainRunningApp }),
    clear() {
      closeDropdownMenu(true);
      for (const dialog of dialogs.slice().reverse()) dialog.Close();
      components.clear();
      routes.clear();
      listeners.clear();
      activeRoute = null;
      Router.MainRunningApp = null;
      renderGlobals();
      renderRoute();
      clearTimeout(toastTimer);
      document.querySelector("#toast").textContent = "";
    },
  };
}
