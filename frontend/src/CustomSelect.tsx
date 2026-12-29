import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';

export type CustomSelectOption = {
  value: string;
  label: string;
  meta?: string;
  keywords?: string;
  dotColor?: string;
};

export type CustomSelectProps = {
  value: string;
  options: CustomSelectOption[];
  onChange: (value: string) => void;
  placeholder?: string;
  ariaLabel?: string;
  searchable?: boolean;
  searchPlaceholder?: string;
  size?: 'sm' | 'md';
  variant?: 'default' | 'ghost';
  highlightActive?: boolean;
  disabled?: boolean;
  className?: string;
  menuMinWidth?: number;
  align?: 'left' | 'right';
};

type MenuLayout = {
  left: number;
  width: number;
  top?: number;
  bottom?: number;
  maxHeight: number;
  direction: 'down' | 'up';
};

function ChevronIcon({ open }: { open: boolean }) {
  return (
    <svg
      className={`qc-select-chevron${open ? ' open' : ''}`}
      viewBox="0 0 16 16"
      aria-hidden="true"
    >
      <path d="M4.25 6.25L8 10l3.75-3.75" />
    </svg>
  );
}

function CheckIcon() {
  return (
    <svg className="qc-select-check" viewBox="0 0 16 16" aria-hidden="true">
      <path d="M3.5 8.4l2.9 2.9 6.1-6.5" />
    </svg>
  );
}

function SearchIcon() {
  return (
    <svg className="qc-select-search-ico" viewBox="0 0 16 16" aria-hidden="true">
      <circle cx="7.2" cy="7.2" r="4.6" />
      <path d="M10.7 10.7l3 3" />
    </svg>
  );
}

export default function CustomSelect({
  value,
  options,
  onChange,
  placeholder = '请选择',
  ariaLabel,
  searchable,
  searchPlaceholder = '输入关键词搜索…',
  size = 'md',
  variant = 'default',
  highlightActive = false,
  disabled = false,
  className = '',
  menuMinWidth,
  align = 'left',
}: CustomSelectProps) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [activeIdx, setActiveIdx] = useState(0);
  const [layout, setLayout] = useState<MenuLayout | null>(null);

  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const listRef = useRef<HTMLDivElement>(null);

  const enableSearch = searchable ?? options.length >= 8;

  const selectedOption = useMemo(
    () => options.find((opt) => opt.value === value),
    [options, value],
  );

  const filteredOptions = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return options;
    return options.filter((opt) => {
      const hay = `${opt.label} ${opt.value} ${opt.meta || ''} ${opt.keywords || ''}`.toLowerCase();
      return hay.includes(q);
    });
  }, [options, query]);

  const computeLayout = useCallback(() => {
    const trigger = triggerRef.current;
    if (!trigger) return;
    const rect = trigger.getBoundingClientRect();
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const pad = 10;
    const gap = 6;

    // 菜单宽度在触发器基础上预留勾选图标与圆点空间，同时不超出视口
    const minW = menuMinWidth ?? (enableSearch ? 210 : 156);
    const width = Math.min(vw - pad * 2, Math.max(rect.width + 20, minW));

    let left = align === 'right' ? rect.right - width : rect.left;
    if (left + width > vw - pad) left = vw - pad - width;
    if (left < pad) left = pad;

    const spaceBelow = vh - rect.bottom - gap - pad;
    const spaceAbove = rect.top - gap - pad;
    const searchExtra = enableSearch ? 46 : 0;
    const desired = Math.min(312, searchExtra + Math.max(1, options.length) * 34 + 14);
    const openUp = spaceBelow < Math.min(desired, 210) && spaceAbove > spaceBelow;

    if (openUp) {
      setLayout({
        left,
        width,
        bottom: vh - rect.top + gap,
        maxHeight: Math.max(140, Math.min(320, spaceAbove)),
        direction: 'up',
      });
    } else {
      setLayout({
        left,
        width,
        top: rect.bottom + gap,
        maxHeight: Math.max(140, Math.min(320, spaceBelow)),
        direction: 'down',
      });
    }
  }, [align, enableSearch, menuMinWidth, options.length]);

  useLayoutEffect(() => {
    if (!open) return;
    computeLayout();
  }, [open, computeLayout, filteredOptions.length]);

  useEffect(() => {
    if (!open) return;
    setQuery('');
    const idx = Math.max(0, options.findIndex((o) => o.value === value));
    setActiveIdx(idx);

    const raf = window.requestAnimationFrame(() => {
      if (enableSearch) {
        searchRef.current?.focus({ preventScroll: true });
      }
      const selectedEl = listRef.current?.querySelector<HTMLElement>('[aria-selected="true"]');
      selectedEl?.scrollIntoView({ block: 'nearest' });
    });

    const onPointerDown = (e: PointerEvent) => {
      const target = e.target as Node | null;
      if (!target) return;
      if (rootRef.current?.contains(target) || menuRef.current?.contains(target)) return;
      setOpen(false);
    };
    const onResize = () => computeLayout();
    const onScroll = (e: Event) => {
      const target = e.target as Node | null;
      if (target && menuRef.current?.contains(target)) return;
      const rect = triggerRef.current?.getBoundingClientRect();
      if (!rect || rect.bottom < 0 || rect.top > window.innerHeight) {
        setOpen(false);
        return;
      }
      computeLayout();
    };

    window.addEventListener('pointerdown', onPointerDown, true);
    window.addEventListener('resize', onResize);
    window.addEventListener('scroll', onScroll, true);
    return () => {
      window.cancelAnimationFrame(raf);
      window.removeEventListener('pointerdown', onPointerDown, true);
      window.removeEventListener('resize', onResize);
      window.removeEventListener('scroll', onScroll, true);
    };
  }, [open, enableSearch, options, value, computeLayout]);

  useEffect(() => {
    if (activeIdx >= filteredOptions.length) {
      setActiveIdx(Math.max(0, filteredOptions.length - 1));
    }
  }, [activeIdx, filteredOptions.length]);

  const commit = useCallback(
    (nextVal: string) => {
      if (nextVal !== value) onChange(nextVal);
      setOpen(false);
      triggerRef.current?.focus({ preventScroll: true });
    },
    [onChange, value],
  );

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (disabled) return;
    if (!open) {
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp' || e.key === 'Enter' || e.key === ' ') {
        e.preventDefault();
        setOpen(true);
      }
      return;
    }
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      setOpen(false);
      triggerRef.current?.focus({ preventScroll: true });
      return;
    }
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      setActiveIdx((i) => {
        const next = filteredOptions.length ? (i + 1) % filteredOptions.length : 0;
        listRef.current?.children[next]?.scrollIntoView({ block: 'nearest' });
        return next;
      });
      return;
    }
    if (e.key === 'ArrowUp') {
      e.preventDefault();
      setActiveIdx((i) => {
        const next = filteredOptions.length ? (i - 1 + filteredOptions.length) % filteredOptions.length : 0;
        listRef.current?.children[next]?.scrollIntoView({ block: 'nearest' });
        return next;
      });
      return;
    }
    if (e.key === 'Home' && filteredOptions.length > 0) {
      e.preventDefault();
      setActiveIdx(0);
      listRef.current?.children[0]?.scrollIntoView({ block: 'nearest' });
      return;
    }
    if (e.key === 'End' && filteredOptions.length > 0) {
      e.preventDefault();
      const last = filteredOptions.length - 1;
      setActiveIdx(last);
      listRef.current?.children[last]?.scrollIntoView({ block: 'nearest' });
      return;
    }
    if (e.key === 'Enter') {
      e.preventDefault();
      const hit = filteredOptions[activeIdx];
      if (hit) commit(hit.value);
    }
  };

  const isFiltered = highlightActive && value !== '';
  const displayLabel = selectedOption ? selectedOption.label : placeholder;
  // 若触发器位于原生 <dialog open> 顶层模态内，需挂载到该 dialog 内部以避开浏览器 top-layer 遮挡与 inert 拦截
  const portalHost =
    typeof document !== 'undefined'
      ? (triggerRef.current?.closest('dialog[open]') ?? document.body)
      : null;

  return (
    <div
      ref={rootRef}
      className={`qc-select qc-select-${size}${variant === 'ghost' ? ' qc-select-ghost' : ''}${isFiltered ? ' is-filtered' : ''}${className ? ` ${className}` : ''}`}
      onKeyDown={handleKeyDown}
    >
      <button
        ref={triggerRef}
        type="button"
        className="qc-select-trigger"
        disabled={disabled}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={ariaLabel || placeholder}
        title={displayLabel}
        onClick={() => {
          if (!disabled) setOpen((v) => !v);
        }}
      >
        <span className={`qc-select-value${!selectedOption ? ' is-placeholder' : ''}`}>
          {selectedOption?.dotColor && (
            <span className="qc-select-dot" style={{ background: selectedOption.dotColor }} aria-hidden="true" />
          )}
          <span className="qc-select-text">{displayLabel}</span>
        </span>
        <ChevronIcon open={open} />
      </button>

      {open &&
        layout &&
        portalHost &&
        createPortal(
          <div
            ref={menuRef}
            className={`qc-select-menu qc-select-menu-${layout.direction}`}
            role="dialog"
            aria-label={ariaLabel || placeholder}
            style={{
              left: `${layout.left}px`,
              width: `${layout.width}px`,
              top: layout.top != null ? `${layout.top}px` : undefined,
              bottom: layout.bottom != null ? `${layout.bottom}px` : undefined,
              maxHeight: `${layout.maxHeight}px`,
            }}
            onKeyDown={handleKeyDown}
          >
            {enableSearch && (
              <div className="qc-select-search">
                <SearchIcon />
                <input
                  ref={searchRef}
                  type="text"
                  className="qc-select-search-input"
                  placeholder={searchPlaceholder}
                  value={query}
                  onChange={(e) => {
                    setQuery(e.target.value);
                    setActiveIdx(0);
                  }}
                />
                {query && (
                  <button
                    type="button"
                    className="qc-select-search-clear"
                    aria-label="清空搜索"
                    onClick={() => {
                      setQuery('');
                      setActiveIdx(0);
                      searchRef.current?.focus({ preventScroll: true });
                    }}
                  >
                    ×
                  </button>
                )}
              </div>
            )}
            <div ref={listRef} className="qc-select-list" role="listbox">
              {filteredOptions.length === 0 ? (
                <div className="qc-select-empty">无匹配选项</div>
              ) : (
                filteredOptions.map((opt, idx) => {
                  const selected = opt.value === value;
                  const highlighted = idx === activeIdx;
                  return (
                    <button
                      key={opt.value}
                      type="button"
                      role="option"
                      aria-selected={selected}
                      className={`qc-select-option${selected ? ' selected' : ''}${highlighted ? ' highlighted' : ''}`}
                      onMouseEnter={() => setActiveIdx(idx)}
                      onClick={() => commit(opt.value)}
                    >
                      {opt.dotColor && (
                        <span className="qc-select-dot" style={{ background: opt.dotColor }} aria-hidden="true" />
                      )}
                      <span className="qc-select-option-label">{opt.label}</span>
                      {opt.meta && <span className="qc-select-option-meta">{opt.meta}</span>}
                      {selected && <CheckIcon />}
                    </button>
                  );
                })
              )}
            </div>
          </div>,
          portalHost,
        )}
    </div>
  );
}
