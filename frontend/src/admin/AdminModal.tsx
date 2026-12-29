import { useEffect, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { IconAlert, IconClose } from './AdminIcons';

export function AdminModal({
  open,
  title,
  subtitle,
  onClose,
  children,
  footer,
  width = 480,
}: {
  open: boolean;
  title: string;
  subtitle?: string;
  onClose: () => void;
  children: ReactNode;
  footer?: ReactNode;
  width?: number;
}) {
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        onClose();
      }
    };
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    window.addEventListener('keydown', onKey);
    return () => {
      document.body.style.overflow = prevOverflow;
      window.removeEventListener('keydown', onKey);
    };
  }, [open, onClose]);

  if (!open || typeof document === 'undefined') return null;

  return createPortal(
    <div
      className="admin-modal-backdrop"
      role="presentation"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        className="admin-modal"
        role="dialog"
        aria-modal="true"
        aria-label={title}
        style={{ maxWidth: width }}
      >
        <div className="admin-modal-head">
          <div className="admin-modal-titles">
            <h3 className="admin-modal-title">{title}</h3>
            {subtitle && <p className="admin-modal-sub">{subtitle}</p>}
          </div>
          <button type="button" className="admin-icon-btn" aria-label="关闭弹窗" onClick={onClose}>
            <IconClose size={16} />
          </button>
        </div>
        <div className="admin-modal-body">{children}</div>
        {footer && <div className="admin-modal-foot">{footer}</div>}
      </div>
    </div>,
    document.body,
  );
}

export function AdminConfirmModal({
  open,
  title,
  description,
  confirmLabel = '确认',
  cancelLabel = '取消',
  tone = 'danger',
  busy = false,
  onConfirm,
  onClose,
}: {
  open: boolean;
  title: string;
  description: ReactNode;
  confirmLabel?: string;
  cancelLabel?: string;
  tone?: 'danger' | 'primary';
  busy?: boolean;
  onConfirm: () => void;
  onClose: () => void;
}) {
  return (
    <AdminModal
      open={open}
      title={title}
      onClose={busy ? () => {} : onClose}
      width={440}
      footer={
        <>
          <button type="button" className="admin-btn" disabled={busy} onClick={onClose}>
            {cancelLabel}
          </button>
          <button
            type="button"
            className={`admin-btn ${tone === 'danger' ? 'admin-btn-danger-solid' : 'admin-btn-primary'}`}
            disabled={busy}
            onClick={onConfirm}
          >
            {busy ? '处理中…' : confirmLabel}
          </button>
        </>
      }
    >
      <div className={`admin-confirm-box ${tone === 'danger' ? 'is-danger' : ''}`}>
        <span className="admin-confirm-ico">
          <IconAlert size={18} />
        </span>
        <div className="admin-confirm-text">{description}</div>
      </div>
    </AdminModal>
  );
}

export function AdminQuotaModal({
  open,
  email,
  initialRpm,
  initialDaily,
  busy = false,
  onSubmit,
  onClose,
}: {
  open: boolean;
  email: string;
  initialRpm: number;
  initialDaily: number;
  busy?: boolean;
  onSubmit: (rpm: number, daily: number) => void;
  onClose: () => void;
}) {
  const [rpm, setRpm] = useState(String(initialRpm));
  const [daily, setDaily] = useState(String(initialDaily));
  const [err, setErr] = useState('');

  useEffect(() => {
    if (open) {
      setRpm(String(initialRpm));
      setDaily(String(initialDaily));
      setErr('');
    }
  }, [open, initialRpm, initialDaily]);

  const applyPreset = (nextRpm: number, nextDaily: number) => {
    setRpm(String(nextRpm));
    setDaily(String(nextDaily));
    setErr('');
  };

  const handleSave = () => {
    const r = Number(rpm.trim());
    const d = Number(daily.trim());
    if (!Number.isInteger(r) || !Number.isInteger(d) || r < -1 || d < -1) {
      setErr('请输入 ≥ -1 的整数（0 表示默认限额，-1 表示白名单不限流）');
      return;
    }
    onSubmit(r, d);
  };

  const rpmNum = Number(rpm.trim());
  const dailyNum = Number(daily.trim());
  const previewText =
    rpmNum === -1 && dailyNum === -1
      ? '白名单不限流（每分钟与每日均无上限）'
      : `${rpmNum === -1 ? '每分钟不限' : rpmNum === 0 ? '120 次/分（默认）' : `${rpmNum} 次/分`} · ${
          dailyNum === -1 ? '每日不限' : dailyNum === 0 ? '200,000 次/日（默认）' : `${dailyNum.toLocaleString('zh-CN')} 次/日`
        }`;

  return (
    <AdminModal
      open={open}
      title="调整用户 API 配额"
      subtitle={email}
      onClose={busy ? () => {} : onClose}
      width={480}
      footer={
        <>
          <button type="button" className="admin-btn" disabled={busy} onClick={onClose}>
            取消
          </button>
          <button type="button" className="admin-btn admin-btn-primary" disabled={busy} onClick={handleSave}>
            {busy ? '保存中…' : '保存配额'}
          </button>
        </>
      }
    >
      <div className="admin-modal-stack">
        <div>
          <div className="admin-field-label">快捷方案</div>
          <div className="admin-preset-row">
            <button type="button" className="admin-preset-btn" onClick={() => applyPreset(0, 0)}>
              <strong>恢复默认</strong>
              <span>120/分 · 20万/日</span>
            </button>
            <button type="button" className="admin-preset-btn" onClick={() => applyPreset(300, 500000)}>
              <strong>高频扩容</strong>
              <span>300/分 · 50万/日</span>
            </button>
            <button type="button" className="admin-preset-btn" onClick={() => applyPreset(-1, -1)}>
              <strong>白名单免限</strong>
              <span>全接口不限流</span>
            </button>
          </div>
        </div>

        <div className="admin-form-grid-2">
          <label className="admin-field">
            <span className="admin-field-label">每分钟上限 (RPM)</span>
            <input
              type="number"
              className="admin-input admin-input-full"
              min={-1}
              value={rpm}
              onChange={(e) => {
                setRpm(e.target.value);
                setErr('');
              }}
            />
            <span className="admin-field-hint">0 恢复默认 · -1 不限流</span>
          </label>
          <label className="admin-field">
            <span className="admin-field-label">每日上限 (Daily)</span>
            <input
              type="number"
              className="admin-input admin-input-full"
              min={-1}
              value={daily}
              onChange={(e) => {
                setDaily(e.target.value);
                setErr('');
              }}
            />
            <span className="admin-field-hint">0 恢复默认 · -1 不限流</span>
          </label>
        </div>

        <div className="admin-preview-pill">
          <span>生效策略：</span>
          <strong>{Number.isInteger(rpmNum) && Number.isInteger(dailyNum) && rpmNum >= -1 && dailyNum >= -1 ? previewText : '请输入合法整数'}</strong>
        </div>

        {err && <div className="admin-error">{err}</div>}
      </div>
    </AdminModal>
  );
}

export function AdminResetPasswordModal({
  open,
  email,
  busy = false,
  onSubmit,
  onClose,
}: {
  open: boolean;
  email: string;
  busy?: boolean;
  onSubmit: (customPassword?: string) => void;
  onClose: () => void;
}) {
  const [mode, setMode] = useState<'auto' | 'custom'>('auto');
  const [customPwd, setCustomPwd] = useState('');
  const [err, setErr] = useState('');

  useEffect(() => {
    if (open) {
      setMode('auto');
      setCustomPwd('');
      setErr('');
    }
  }, [open]);

  const handleConfirm = () => {
    if (mode === 'custom') {
      const trimmed = customPwd.trim();
      if (trimmed.length < 8) {
        setErr('自定义新密码至少需要 8 位字符');
        return;
      }
      onSubmit(trimmed);
      return;
    }
    onSubmit(undefined);
  };

  return (
    <AdminModal
      open={open}
      title="重置用户登录密码"
      subtitle={email}
      onClose={busy ? () => {} : onClose}
      width={460}
      footer={
        <>
          <button type="button" className="admin-btn" disabled={busy} onClick={onClose}>
            取消
          </button>
          <button type="button" className="admin-btn admin-btn-primary" disabled={busy} onClick={handleConfirm}>
            {busy ? '重置中…' : '确认重置密码'}
          </button>
        </>
      }
    >
      <div className="admin-modal-stack">
        <div className="admin-range admin-range-full">
          <button
            type="button"
            className={mode === 'auto' ? 'active' : ''}
            onClick={() => {
              setMode('auto');
              setErr('');
            }}
          >
            自动生成 12 位随机密码
          </button>
          <button
            type="button"
            className={mode === 'custom' ? 'active' : ''}
            onClick={() => {
              setMode('custom');
              setErr('');
            }}
          >
            指定自定义新密码
          </button>
        </div>

        {mode === 'auto' ? (
          <p className="admin-modal-note">
            系统将为 <strong>{email}</strong> 生成 12 位高强度临时密码并即时展示，方便复制发给用户。重置后该用户所有既有登录会话将自动失效。
          </p>
        ) : (
          <label className="admin-field">
            <span className="admin-field-label">自定义新密码（≥ 8 位）</span>
            <input
              type="text"
              className="admin-input admin-input-full"
              placeholder="请输入至少 8 位新密码…"
              autoFocus
              value={customPwd}
              onChange={(e) => {
                setCustomPwd(e.target.value);
                setErr('');
              }}
            />
            <span className="admin-field-hint">重置后该用户既有登录会话将自动失效</span>
          </label>
        )}

        {err && <div className="admin-error">{err}</div>}
      </div>
    </AdminModal>
  );
}
