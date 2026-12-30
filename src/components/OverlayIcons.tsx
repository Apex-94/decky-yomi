import { FC } from "react";

interface IconProps {
  size?: number;
}

const baseProps = (size: number) => ({
  width: size,
  height: size,
  viewBox: "0 0 16 16",
  fill: "none",
  stroke: "currentColor",
  strokeWidth: 1.6,
  strokeLinecap: "round" as const,
  strokeLinejoin: "round" as const,
  "aria-hidden": true as const,
  style: { flexShrink: 0, display: "inline-block", verticalAlign: "-2px" },
});

export const IconBook: FC<IconProps> = ({ size = 13 }) => (
  <svg {...baseProps(size)}>
    <path d="M2.5 3.5A1.5 1.5 0 0 1 4 2h3.5v11.5H4a1.5 1.5 0 0 0-1.5 1V3.5Z" />
    <path d="M13.5 3.5A1.5 1.5 0 0 0 12 2H8.5v11.5H12a1.5 1.5 0 0 1 1.5 1V3.5Z" />
  </svg>
);

export const IconSparkle: FC<IconProps> = ({ size = 13 }) => (
  <svg {...baseProps(size)}>
    <path d="M8 2 9.4 6.6 14 8l-4.6 1.4L8 14l-1.4-4.6L2 8l4.6-1.4L8 2Z" />
  </svg>
);

export const IconChat: FC<IconProps> = ({ size = 13 }) => (
  <svg {...baseProps(size)}>
    <path d="M2.5 4A1.5 1.5 0 0 1 4 2.5h8A1.5 1.5 0 0 1 13.5 4v5.5A1.5 1.5 0 0 1 12 11H6.5L3 13.5V11H4A1.5 1.5 0 0 1 2.5 9.5V4Z" />
  </svg>
);

export const IconRefresh: FC<IconProps> = ({ size = 13 }) => (
  <svg {...baseProps(size)}>
    <path d="M13 8a5 5 0 1 1-1.3-3.4" />
    <path d="M13 2.5v3h-3" />
  </svg>
);

export const IconSearch: FC<IconProps> = ({ size = 13 }) => (
  <svg {...baseProps(size)}>
    <circle cx="7" cy="7" r="4" />
    <path d="m10 10 3.5 3.5" />
  </svg>
);

export const IconSave: FC<IconProps> = ({ size = 13 }) => (
  <svg {...baseProps(size)}>
    <path d="M3 2.5h8l2 2V13a.5.5 0 0 1-.5.5h-9A.5.5 0 0 1 3 13V2.5Z" />
    <path d="M5.5 2.5v3h4.5v-3" />
    <rect x="5" y="9" width="6" height="4.5" />
  </svg>
);
