import { FC, useState, useEffect, useRef } from "react";
import { findModuleChild, showModal, ModalRoot, Focusable, GamepadButton, findSP } from "@decky/ui";
import { toaster } from "@decky/api";
import { shortcutManager, OverlayState } from "../utils/shortcutManager";
import { OverlayResultsCard } from "./OverlayResultsCard";
import { HoldCaptureBadge, RegionGuideOverlay } from "./RegionGuideOverlay";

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
  useEffect(() => {
    shortcutManager.setModalMounted(true);
    return () => shortcutManager.setModalMounted(false);
  }, []);

  const cancelHeld = useRef(false);
  const handleCancel = () => {
    if (!cancelHeld.current) void shortcutManager.requestDismissAfterRelease();
  };

  return (
    <ModalRoot onCancel={handleCancel} closeModal={closeModal} bAllowFullSize bHideCloseIcon>
      <Focusable
        preferredFocus
        onCancelButton={handleCancel}
        onButtonDown={(evt) => {
          if (evt.detail.button === GamepadButton.CANCEL) cancelHeld.current = true;
          const button = {
            [GamepadButton.DIR_UP]: "DPAD_UP",
            [GamepadButton.DIR_DOWN]: "DPAD_DOWN",
            [GamepadButton.DIR_LEFT]: "DPAD_LEFT",
            [GamepadButton.DIR_RIGHT]: "DPAD_RIGHT",
            [GamepadButton.BUMPER_LEFT]: "L1",
            [GamepadButton.BUMPER_RIGHT]: "R1",
            [GamepadButton.OK]: "A",
            [GamepadButton.SECONDARY]: "X",
          }[evt.detail.button];
          if (button) shortcutManager.handleModalButton(button, evt.detail.is_repeat);
          shortcutManager.resetAutoDismiss();
          evt.stopPropagation();
        }}
        onButtonUp={(evt) => {
          if (evt.detail.button === GamepadButton.OPTIONS) shortcutManager.handleModalButton("Y");
          if (evt.detail.button === GamepadButton.CANCEL && cancelHeld.current) {
            cancelHeld.current = false;
            handleCancel();
          }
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

  useEffect(() => {
    return shortcutManager.subscribe((newState) => {
      setState(newState);
    });
  }, []);

  // Inline rendering cannot transfer controller focus away from the game.
  useEffect(() => {
    if (!state.visible) return;
    let active = true;
    const closed = () => {
      if (!active) return;
      active = false;
      shortcutManager.dismiss();
    };
    try {
      const targetWin = typeof findSP === "function" ? findSP() || window : window;
      const handle = showModal(<OverlayModalHost />, targetWin, {
        strTitle: "Decky Yomi",
        bHideActionIcons: true,
        bNeverPopOut: true,
        fnOnClose: closed,
      });
      if (!handle?.Close) throw new Error("Missing Steam modal handle");
      handle.ClosedPromise?.then(closed);
      return () => {
        if (!active) return;
        active = false;
        handle.Close();
      };
    } catch (error) {
      console.warn("Decky Yomi could not open the Steam modal", error);
      closed();
      toaster.toast({ title: "Decky Yomi", body: "Could not open the overlay. Use the Read tab in Quick Access." });
    }
  }, [state.visible]);

  const isVisible = state.visible || state.holding || state.regionPreview.visible;

  return (
    <>
      {isVisible && <CompositionRequest level={state.visible ? UIComposition.Overlay : UIComposition.Notification} />}
      <RegionGuideOverlay preview={state.regionPreview} />

      <div
        id="decky-yomi-overlay-container"
        style={{
          position: "fixed",
          bottom: "36px",
          left: "50%",
          transform: "translateX(-50%)",
          zIndex: 899999,
          pointerEvents: "none",
          opacity: state.holding && !state.visible ? 1 : 0,
          transition: "opacity 0.15s ease",
          boxSizing: "border-box",
        }}
      >
        {state.holding && !state.visible && <HoldCaptureBadge triggerButton={state.triggerButton} />}
      </div>
    </>
  );
};
