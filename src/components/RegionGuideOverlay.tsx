import { FC } from "react";
import type { RegionPreview } from "../utils/shortcutManager";

export const RegionGuideOverlay: FC<{ preview: RegionPreview }> = ({ preview }) => {
  if (!preview.visible) return null;
  return (
    <div
      id="decky-yomi-region-guide"
      style={{
        position: "fixed",
        inset: 0,
        zIndex: 899990,
        pointerEvents: "none",
      }}
    >
      <div style={{ position: "absolute", top: 0, left: 0, right: 0, height: `${preview.y}%`, background: "rgba(0, 0, 0, 0.42)" }} />
      <div style={{ position: "absolute", top: `${preview.y + preview.h}%`, left: 0, right: 0, bottom: 0, background: "rgba(0, 0, 0, 0.42)" }} />
      <div style={{ position: "absolute", top: `${preview.y}%`, left: 0, width: `${preview.x}%`, height: `${preview.h}%`, background: "rgba(0, 0, 0, 0.42)" }} />
      <div style={{ position: "absolute", top: `${preview.y}%`, left: `${preview.x + preview.w}%`, right: 0, height: `${preview.h}%`, background: "rgba(0, 0, 0, 0.42)" }} />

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
        <div style={{ position: "absolute", top: -2, left: -2, width: 16, height: 16, borderTop: "3px solid #79c0ff", borderLeft: "3px solid #79c0ff" }} />
        <div style={{ position: "absolute", top: -2, right: -2, width: 16, height: 16, borderTop: "3px solid #79c0ff", borderRight: "3px solid #79c0ff" }} />
        <div style={{ position: "absolute", bottom: -2, left: -2, width: 16, height: 16, borderBottom: "3px solid #79c0ff", borderLeft: "3px solid #79c0ff" }} />
        <div style={{ position: "absolute", bottom: -2, right: -2, width: 16, height: 16, borderBottom: "3px solid #79c0ff", borderRight: "3px solid #79c0ff" }} />

        <div style={{ position: "absolute", left: 0, right: 0, top: "33.3%", borderTop: "1px dashed rgba(121, 192, 255, 0.45)" }} />
        <div style={{ position: "absolute", left: 0, right: 0, top: "50%", borderTop: "1px solid rgba(255, 215, 0, 0.55)" }} />
        <div style={{ position: "absolute", left: 0, right: 0, top: "66.6%", borderTop: "1px dashed rgba(121, 192, 255, 0.45)" }} />

        <div style={{ position: "absolute", top: 0, bottom: 0, left: "33.3%", borderLeft: "1px dashed rgba(121, 192, 255, 0.35)" }} />
        <div style={{ position: "absolute", top: 0, bottom: 0, left: "50%", borderLeft: "1px solid rgba(255, 215, 0, 0.45)" }} />
        <div style={{ position: "absolute", top: 0, bottom: 0, left: "66.6%", borderLeft: "1px dashed rgba(121, 192, 255, 0.35)" }} />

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
  );
};

export const HoldCaptureBadge: FC<{ triggerButton: string }> = ({ triggerButton }) => (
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
    <span>Holding <strong>{triggerButton || "L4"}</strong> to read dialogue...</span>
  </div>
);
