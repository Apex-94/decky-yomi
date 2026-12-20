import { FC, useState, useEffect, useRef } from "react";
import { findModuleChild, showModal, ModalRoot, Focusable, findSP } from "@decky/ui";
import type { ShowModalResult } from "@decky/ui";
import { shortcutManager, OverlayState } from "../utils/shortcutManager";
import { OverlayResultsCard } from "./OverlayResultsCard";

enum UIComposition {
  Hidden = 0,
  Notification = 1,
  Overlay = 2,
  Opaque = 3,
  OverlayKeyboard = 4,
}

// Find Steam's internal composition request hook to surface CEF over Gamescope
const useUIComposition: ((composition: UIComposition) => void) | undefined =
  typeof findModuleChild === "function"
    ? findModuleChild((m: any) => {
        if (typeof m !== "object" || !m) return undefined;
        for (const prop in m) {
          const fn = m[prop];
          if (
            typeof fn === "function" &&
            fn.toString().includes("AddMinimumCompositionStateRequest") &&
            fn.toString().includes("ChangeMinimumCompositionStateRequest") &&
            fn.toString().includes("RemoveMinimumCompositionStateRequest") &&
            !fn.toString().includes("m_mapCompositionStateRequests")
          ) {
            return fn;
          }
        }
      })
    : undefined;

const CompositionRequest: FC<{ level: UIComposition }> = ({ level }) => {
  if (useUIComposition) {
    useUIComposition(level);
  }
  return null;
};

const OverlayModalHost: FC<{ closeModal?: () => void }> = ({ closeModal }) => {
  const handleCancel = () => {
    void shortcutManager.requestDismissAfterRelease();
  };

  return (
    <ModalRoot onCancel={handleCancel} closeModal={closeModal} bAllowFullSize bHideCloseIcon>
      <Focusable
        preferredFocus
        onCancelButton={handleCancel}
        onButtonDown={(evt) => {
          shortcutManager.resetAutoDismiss();
          evt.stopPropagation();
        }}
        onButtonUp={(evt) => {
          shortcutManager.resetAutoDismiss();
          evt.stopPropagation();
        }}
        style={{ display: "flex", justifyContent: "center" }}
      >
        <OverlayResultsCard />
      </Focusable>
    </ModalRoot>
  );
};

export const InGameOverlay: FC = () => {
  const [state, setState] = useState<OverlayState>(shortcutManager.getState());
  const modalRef = useRef<ShowModalResult | null>(null);
  const [modalActive, setModalActive] = useState<boolean>(false);

  useEffect(() => {
    return shortcutManager.subscribe((newState) => {
      setState(newState);
    });
  }, []);

  // Open/close native Steam Modal when interactive overlay becomes visible so ABXY/DPAD don't leak to game
  useEffect(() => {
    if (state.visible && !modalRef.current && typeof showModal === "function") {
      try {
        const targetWin = typeof findSP === "function" ? findSP() || window : window;
        modalRef.current = showModal(<OverlayModalHost />, targetWin, {
          strTitle: "Decky Yomi",
          bHideActionIcons: true,
          fnOnClose: () => {
            modalRef.current = null;
            setModalActive(false);
            if (shortcutManager.getState().visible) {
              shortcutManager.dismiss();
            }
          },
        });
        setModalActive(true);
      } catch (e) {
        console.warn("showModal fallback to inline overlay:", e);
        modalRef.current = null;
        setModalActive(false);
      }
    } else if (!state.visible && modalRef.current) {
      const handle = modalRef.current;
      modalRef.current = null;
      setModalActive(false);
      try {
        handle.Close();
      } catch {}
    }
  }, [state.visible]);

  useEffect(() => {
    return () => {
      if (modalRef.current) {
        try {
          modalRef.current.Close();
        } catch {}
        modalRef.current = null;
      }
    };
  }, []);

  const preview = state.regionPreview;
  const showInlineCard = state.visible && !modalActive;
  const isVisible = showInlineCard || state.holding || preview.visible;

  return (
    <>
      {isVisible && <CompositionRequest level={showInlineCard ? UIComposition.Overlay : UIComposition.Notification} />}

      {/* Live OCR Region Helper Lines Overlay */}
      {preview.visible && (
        <div
          id="decky-yomi-region-guide"
          style={{
            position: "fixed",
            inset: 0,
            zIndex: 899990,
            pointerEvents: "none",
          }}
        >
          {/* Dimmed outer masks */}
          <div style={{ position: "absolute", top: 0, left: 0, right: 0, height: `${preview.y}%`, background: "rgba(0, 0, 0, 0.42)" }} />
          <div style={{ position: "absolute", top: `${preview.y + preview.h}%`, left: 0, right: 0, bottom: 0, background: "rgba(0, 0, 0, 0.42)" }} />
          <div style={{ position: "absolute", top: `${preview.y}%`, left: 0, width: `${preview.x}%`, height: `${preview.h}%`, background: "rgba(0, 0, 0, 0.42)" }} />
          <div style={{ position: "absolute", top: `${preview.y}%`, left: `${preview.x + preview.w}%`, right: 0, height: `${preview.h}%`, background: "rgba(0, 0, 0, 0.42)" }} />

          {/* Active capture box with dashed border, corner brackets & alignment helper lines */}
          <div
            style={{
              position: "absolute",
              left: `${preview.x}%`,
              top: `${preview.y}%`,
              width: `${preview.w}%`,
              height: `${preview.h}%`,
              border: "2px dashed #58a6ff",
              boxShadow: "0 0 0 1px rgba(0, 0, 0, 0.7), inset 0 0 18px rgba(88, 166, 255, 0.14)",
              boxSizing: "border-box",
            }}
          >
            {/* Corner brackets */}
            <div style={{ position: "absolute", top: -2, left: -2, width: 16, height: 16, borderTop: "3px solid #79c0ff", borderLeft: "3px solid #79c0ff" }} />
            <div style={{ position: "absolute", top: -2, right: -2, width: 16, height: 16, borderTop: "3px solid #79c0ff", borderRight: "3px solid #79c0ff" }} />
            <div style={{ position: "absolute", bottom: -2, left: -2, width: 16, height: 16, borderBottom: "3px solid #79c0ff", borderLeft: "3px solid #79c0ff" }} />
            <div style={{ position: "absolute", bottom: -2, right: -2, width: 16, height: 16, borderBottom: "3px solid #79c0ff", borderRight: "3px solid #79c0ff" }} />

            {/* Horizontal alignment helper lines (thirds + center baseline) */}
            <div style={{ position: "absolute", left: 0, right: 0, top: "33.3%", borderTop: "1px dashed rgba(121, 192, 255, 0.45)" }} />
            <div style={{ position: "absolute", left: 0, right: 0, top: "50%", borderTop: "1px solid rgba(255, 215, 0, 0.55)" }} />
            <div style={{ position: "absolute", left: 0, right: 0, top: "66.6%", borderTop: "1px dashed rgba(121, 192, 255, 0.45)" }} />

            {/* Vertical alignment helper lines (thirds + center) */}
            <div style={{ position: "absolute", top: 0, bottom: 0, left: "33.3%", borderLeft: "1px dashed rgba(121, 192, 255, 0.35)" }} />
            <div style={{ position: "absolute", top: 0, bottom: 0, left: "50%", borderLeft: "1px solid rgba(255, 215, 0, 0.45)" }} />
            <div style={{ position: "absolute", top: 0, bottom: 0, left: "66.6%", borderLeft: "1px dashed rgba(121, 192, 255, 0.35)" }} />

            {/* Coordinate label badge */}
            <div
              style={{
                position: "absolute",
                top: preview.y > 6 ? "-26px" : "6px",
                left: "6px",
                background: "rgba(16, 20, 28, 0.92)",
                color: "#79c0ff",
                border: "1px solid rgba(88, 166, 255, 0.6)",
                borderRadius: "6px",
                padding: "2px 8px",
                fontSize: "12px",
                fontWeight: 600,
                whiteSpace: "nowrap",
              }}
            >
              📐 OCR Box: X {preview.x}% · Y {preview.y}% · {preview.w}% × {preview.h}%
            </div>
          </div>
        </div>
      )}

      <div
        id="decky-yomi-overlay-container"
        style={{
          position: "fixed",
          bottom: "36px",
          left: "50%",
          transform: "translateX(-50%)",
          zIndex: 899999,
          pointerEvents: showInlineCard ? "auto" : "none",
          opacity: showInlineCard || (state.holding && !state.visible) ? 1 : 0,
          transition: "opacity 0.15s ease",
          boxSizing: "border-box",
        }}
      >
        {/* Hold feedback badge */}
        {state.holding && !state.visible && (
          <div
            style={{
              background: "rgba(16, 20, 28, 0.95)",
              color: "#FFFFFF",
              borderRadius: "24px",
              padding: "10px 22px",
              display: "flex",
              alignItems: "center",
              gap: "12px",
              border: "1px solid rgba(88, 166, 255, 0.4)",
              boxShadow: "0 10px 30px rgba(0, 0, 0, 0.8)",
              fontSize: "14px",
              fontWeight: 600,
              letterSpacing: "0.2px",
            }}
          >
            <span style={{ fontSize: "16px" }}>📖</span>
            <span>Holding <strong>{state.triggerButton || "L4"}</strong> to read dialogue...</span>
          </div>
        )}

        {/* Fallback inline card if showModal is unavailable */}
        {showInlineCard && <OverlayResultsCard />}
      </div>
    </>
  );
};
