// The compiled plugin resolves these globals when its ES module is imported.
const h = React.createElement;
const jsx = (type, props, key) => h(type, key === undefined ? props : { ...props, key });
window.SP_REACT = React;
window.SP_REACTDOM = ReactDOM;
window.SP_JSX = { jsx, jsxs: jsx, Fragment: React.Fragment };

function Field({ label, description, control }) {
  return h("label", { className: "field" }, label, description && h("small", null, description), control);
}
function button({ children, onClick, disabled, style, className }) {
  return h("button", { type: "button", className: ["deck-button", className].filter(Boolean).join(" "), onClick, disabled, style }, children);
}

export function installLoader({ call, ownerChanged, trace }) {
  const QuickAccess = React.createContext(false);
  const components = new Map();
  const routes = new Map();
  const listeners = new Map();
  let activeRoute = null;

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
    document.querySelector("#globals").style.visibility = level ? "visible" : "hidden";
    trace("Composition · " + (["hidden", "notification", "overlay", "opaque", "keyboard"][level] ?? level));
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

  function showModal(element, _window, options = {}) {
    const dialog = document.createElement("dialog");
    dialog.setAttribute("aria-label", options.strTitle || "Plugin dialog");
    document.body.append(dialog);
    const root = ReactDOM.createRoot(dialog);
    function Close() {
      if (!dialog.open) return;
      dialog.close();
      dialogs.splice(dialogs.indexOf(handle), 1);
      queueMicrotask(() => { root.unmount(); dialog.remove(); });
      options.fnOnClose?.();
      ownerChanged();
    }
    const handle = { Close };
    dialogs.push(handle);
    dialog.oncancel = event => {
      event.preventDefault();
      const cancel = dialog.querySelector("[data-modal-root]");
      if (cancel) cancel.dispatchEvent(new Event("decky-cancel"));
      else Close();
    };
    root.render(React.cloneElement(element, { closeModal: Close }));
    dialog.showModal();
    ownerChanged();
    return handle;
  }

  function ModalRoot({ onCancel, children }) {
    const node = React.useRef(null);
    React.useEffect(() => {
      const root = node.current;
      if (!onCancel) return;
      root.addEventListener("decky-cancel", onCancel);
      return () => root.removeEventListener("decky-cancel", onCancel);
    }, [onCancel]);
    return h("div", { ref: node, "data-modal-root": true }, children);
  }

  function ConfirmModal({ strTitle, strDescription, strOKButtonText = "Confirm", strCancelButtonText = "Cancel", onOK, onCancel, closeModal }) {
    return h(ModalRoot, { onCancel: () => { onCancel?.(); closeModal?.(); } },
      h("div", { className: "confirm-modal" },
        strTitle && h("h3", null, strTitle),
        strDescription && h("p", null, strDescription),
        h("div", { className: "confirm-actions" },
          button({ children: strCancelButtonText, onClick: () => { onCancel?.(); closeModal?.(); } }),
          button({ children: strOKButtonText, onClick: () => { onOK?.(); closeModal?.(); } })
        )
      )
    );
  }

  function Tabs({ activeTab, onShowTab, tabs = [] }) {
    const current = tabs.find(t => t.id === activeTab) || tabs[0];
    return h("div", { className: "deck-tabs" },
      h("div", { className: "deck-tab-bar" },
        tabs.map(t => button({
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
    PanelSection: ({ title, children }) => h("section", null, title && h("h2", null, title), children),
    PanelSectionRow: ({ children }) => h("div", { className: "row" }, children),
    ButtonItem: button,
    DialogButton: button,
    Focusable: ({ children, style, className }) => h("div", { style, className }, children),
    TextField: ({ label, description, value, onChange, onBlur, placeholder }) =>
      h(Field, { label, description, control: h("input", { value, onChange, onBlur, placeholder }) }),
    ToggleField: ({ label, description, checked, onChange }) =>
      h(Field, { label, description, control: h("input", { type: "checkbox", checked, onChange: e => onChange(e.target.checked) }) }),
    SliderField: ({ label, description, value, min, max, step, onChange }) =>
      h(Field, { label, description, control: h("input", { type: "range", value, min, max, step, onChange: e => onChange(Number(e.target.value)) }) }),
    DropdownItem: ({ label, description, rgOptions, selectedOption, onChange }) =>
      h(Field, { label, description, control: h("select", {
        value: rgOptions.findIndex(option => option.data === selectedOption),
        onChange: e => onChange(rgOptions[Number(e.target.value)]),
      }, rgOptions.map((option, i) => h("option", { key: i, value: i }, option.label))) }),
    ProgressBarWithInfo: ({ nProgress = 0, sOperationText }) =>
      h("div", { className: "progress-wrap" }, sOperationText && h("small", null, sOperationText), h("progress", { max: 100, value: nProgress })),
    ProgressBar: ({ nProgress = 0 }) => h("progress", { max: 100, value: nProgress }),
    Spinner: () => h("span", { className: "spinner", "aria-label": "Loading" }, "⏳"),
    Marquee: ({ children }) => h("span", { className: "marquee" }, children),
    Tabs,
    ConfirmModal,
    Navigation,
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

  return {
    QuickAccessProvider: QuickAccess.Provider,
    modalOpen: () => dialogs.length > 0,
    routeOpen: () => Boolean(activeRoute && routes.has(activeRoute)),
    closeRoute: () => Navigation.NavigateBack(),
    clear() {
      for (const dialog of dialogs.slice().reverse()) dialog.Close();
      components.clear();
      routes.clear();
      listeners.clear();
      activeRoute = null;
      renderGlobals();
      renderRoute();
      clearTimeout(toastTimer);
      document.querySelector("#toast").textContent = "";
    },
  };
}
