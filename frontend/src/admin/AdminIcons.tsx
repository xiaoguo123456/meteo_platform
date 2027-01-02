import type { SVGProps } from 'react';

type IconProps = SVGProps<SVGSVGElement> & { size?: number };

function Svg({ size = 16, children, ...rest }: IconProps) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 18 18"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.6"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      {...rest}
    >
      {children}
    </svg>
  );
}

export function IconOverview(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M2.5 14.5h13" />
      <path d="M3.5 11.2 7 7.6l3 2.5 4.5-5.6" />
      <path d="M12.2 4.5h2.3v2.3" />
    </Svg>
  );
}

export function IconUsers(props: IconProps) {
  return (
    <Svg {...props}>
      <circle cx="7" cy="6.2" r="2.6" />
      <path d="M2.5 14.5c.4-2.5 2.2-3.9 4.5-3.9s4.1 1.4 4.5 3.9" />
      <path d="M12.3 4.4a2.2 2.2 0 0 1 0 4.2" />
      <path d="M15.5 14.5c-.2-1.8-1.3-3-2.9-3.4" />
    </Svg>
  );
}

export function IconApi(props: IconProps) {
  return (
    <Svg {...props}>
      <rect x="2.5" y="3.2" width="13" height="11.6" rx="2.4" />
      <path d="m6 7.5 2 1.8-2 1.8" />
      <path d="M9.8 11.1h2.7" />
    </Svg>
  );
}

export function IconStations(props: IconProps) {
  return (
    <Svg {...props}>
      <ellipse cx="9" cy="4.8" rx="5.5" ry="2.1" />
      <path d="M3.5 4.8v4.2c0 1.2 2.5 2.1 5.5 2.1s5.5-.9 5.5-2.1V4.8" />
      <path d="M3.5 9v4.2c0 1.2 2.5 2.1 5.5 2.1s5.5-.9 5.5-2.1V9" />
    </Svg>
  );
}

export function IconKnowledge(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M3.2 4.2A1.7 1.7 0 0 1 4.9 2.5H9v12.3H4.9a1.7 1.7 0 0 0-1.7 1.2V4.2Z" />
      <path d="M14.8 4.2a1.7 1.7 0 0 0-1.7-1.7H9v12.3h4.1a1.7 1.7 0 0 1 1.7 1.2V4.2Z" />
    </Svg>
  );
}

export function IconDownloads(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M9 3v8.2" />
      <path d="m5.8 8.3 3.2 3.2 3.2-3.2" />
      <path d="M3.2 12.6v1.2a1.4 1.4 0 0 0 1.4 1.4h8.8a1.4 1.4 0 0 0 1.4-1.4v-1.2" />
    </Svg>
  );
}

export function IconFeedback(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M3.2 4.4A1.8 1.8 0 0 1 5 2.6h8a1.8 1.8 0 0 1 1.8 1.8v6.2a1.8 1.8 0 0 1-1.8 1.8H7.4l-3.4 2.7v-2.7H5a1.8 1.8 0 0 1-1.8-1.8V4.4Z" />
      <path d="M6.3 6.5h5.4M6.3 9h3.4" />
    </Svg>
  );
}

export function IconSystem(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M2.5 9h3l1.8-4.5 2.4 9 1.8-4.5h4" />
    </Svg>
  );
}

export function IconRefresh(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M14.5 9a5.5 5.5 0 1 1-1.4-3.7" />
      <path d="M14.5 3.3v2.5H12" />
    </Svg>
  );
}

export function IconSearch(props: IconProps) {
  return (
    <Svg {...props}>
      <circle cx="8" cy="8" r="4.8" />
      <path d="m11.8 11.8 3 3" />
    </Svg>
  );
}

export function IconSidebarToggle(props: IconProps) {
  return (
    <Svg {...props}>
      <rect x="2.5" y="3" width="13" height="12" rx="2.2" />
      <path d="M6.8 3v12" />
    </Svg>
  );
}

export function IconMenu(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M3 5h12M3 9h12M3 13h12" />
    </Svg>
  );
}

export function IconClose(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="m4.5 4.5 9 9M13.5 4.5l-9 9" />
    </Svg>
  );
}

export function IconHome(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M11.2 4.5 6.8 9l4.4 4.5" />
    </Svg>
  );
}

export function IconShield(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="M9 2.5 14.5 4.8v4.1c0 3.2-2.2 5.6-5.5 6.6-3.3-1-5.5-3.4-5.5-6.6V4.8L9 2.5Z" />
      <path d="m6.7 9 1.6 1.6 3.2-3.4" />
    </Svg>
  );
}

export function IconCopy(props: IconProps) {
  return (
    <Svg {...props}>
      <rect x="6.5" y="6.5" width="8.2" height="8.2" rx="1.6" />
      <path d="M11.5 6.5V4.8a1.5 1.5 0 0 0-1.5-1.5H4.8a1.5 1.5 0 0 0-1.5 1.5V10a1.5 1.5 0 0 0 1.5 1.5h1.7" />
    </Svg>
  );
}

export function IconCheck(props: IconProps) {
  return (
    <Svg {...props}>
      <path d="m4 9.3 3.2 3.2L14 5.6" />
    </Svg>
  );
}

export function IconAlert(props: IconProps) {
  return (
    <Svg {...props}>
      <circle cx="9" cy="9" r="6.3" />
      <path d="M9 6v3.5" />
      <circle cx="9" cy="12.2" r=".6" fill="currentColor" stroke="none" />
    </Svg>
  );
}
