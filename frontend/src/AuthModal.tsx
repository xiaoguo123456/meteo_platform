import { useEffect, useState } from 'react';
import type { FormEvent } from 'react';
import { getSignupAttribution } from './attribution';
import { mutateJson } from './net';

async function postAuth(
  url: string,
  body: { email: string; password: string; source?: string; referrer?: string; landing_page?: string },
) {
  return mutateJson<{ email: string; is_admin?: boolean }>(url, { method: 'POST', body, timeout: 15000 });
}

const EMAIL_DOMAIN_TYPOS: Record<string, string> = {
  'qq.c0m': 'qq.com',
  'qq.con': 'qq.com',
  'qq.cm': 'qq.com',
  '163.c0m': '163.com',
  '163.con': '163.com',
  '126.c0m': '126.com',
  '126.con': '126.com',
  'gmial.com': 'gmail.com',
  'gamil.com': 'gmail.com',
  'gmail.con': 'gmail.com',
  'homtail.com': 'hotmail.com',
  'hotmial.com': 'hotmail.com',
  'outlok.com': 'outlook.com',
  'outlook.con': 'outlook.com',
};

function suggestEmailFix(raw: string): string | null {
  const trimmed = raw.trim();
  const at = trimmed.lastIndexOf('@');
  if (at <= 0) return null;
  const dom = trimmed.slice(at + 1).toLowerCase();
  const fixed = EMAIL_DOMAIN_TYPOS[dom];
  return fixed ? `${trimmed.slice(0, at + 1)}${fixed}` : null;
}

export default function AuthModal({
  open,
  initialMode = 'login',
  onClose,
  onSuccess,
}: {
  open: boolean;
  initialMode?: 'login' | 'register';
  onClose: () => void;
  onSuccess: (email: string, isAdmin?: boolean) => void;
}) {
  const [mode, setMode] = useState<'login' | 'register'>(initialMode);
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (open) {
      setMode(initialMode);
      setError('');
      setBusy(false);
    }
  }, [open, initialMode]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    addEventListener('keydown', onKey);
    return () => removeEventListener('keydown', onKey);
  }, [open, onClose]);

  if (!open) return null;

  const isRegister = mode === 'register';
  const emailSuggestion = isRegister ? suggestEmailFix(email) : null;
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError('');
    try {
      const payload = isRegister ? { email, password, ...getSignupAttribution() } : { email, password };
      const res = await postAuth(isRegister ? '/api/auth/register' : '/api/auth/login', payload);
      setPassword('');
      onSuccess(res.email, Boolean(res.is_admin));
      onClose();
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  };

  return (
    <div
      className="auth-modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label={isRegister ? '注册账号' : '登录账号'}
      onPointerDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="auth-modal">
        <div className="auth-modal-head">
          <div className="auth-modal-brand">
            <svg className="brand-mark" viewBox="0 0 24 24" aria-hidden="true">
              <rect x="2" y="2" width="20" height="20" rx="6" fill="#165DFF" />
              <path d="M6.5 14.5c2.2-4.2 5.2-5.8 11-5.8-1.8 4.4-4.8 7-11 5.8Z" fill="#fff" />
              <circle cx="15.8" cy="15.2" r="2.1" fill="#94BFFF" />
            </svg>
            <div>
              <strong>{isRegister ? '注册晴川观象账号' : '登录晴川观象'}</strong>
              <small>登录后可免费下载全量新能源场站数据集、获取专属气象 API Token 及使用虚拟电厂功能</small>
            </div>
          </div>
          <button type="button" className="auth-modal-close" aria-label="关闭登录弹窗" onClick={onClose}>
            ×
          </button>
        </div>

        <div className="arco-segmented auth-modal-tabs" role="tablist">
          <button
            type="button"
            role="tab"
            aria-selected={!isRegister}
            className={!isRegister ? 'active' : ''}
            onClick={() => {
              setMode('login');
              setError('');
            }}
          >
            账号登录
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={isRegister}
            className={isRegister ? 'active' : ''}
            onClick={() => {
              setMode('register');
              setError('');
            }}
          >
            快速注册
          </button>
        </div>

        <form className="auth-modal-form" onSubmit={submit}>
          <label>
            <span>邮箱</span>
            <input
              required
              autoFocus
              type="email"
              autoComplete="email"
              maxLength={254}
              placeholder="name@example.com"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
            />
            {emailSuggestion && (
              <span style={{ fontSize: 12, color: '#B27B00', marginTop: 4, display: 'flex', alignItems: 'center', gap: 6 }}>
                <span>邮箱域名疑似拼写有误，是否想输入 <b>{emailSuggestion}</b>？</span>
                <button
                  type="button"
                  style={{ border: 'none', background: 'none', color: '#165DFF', cursor: 'pointer', padding: 0, fontWeight: 600 }}
                  onClick={() => setEmail(emailSuggestion)}
                >
                  一键修正
                </button>
              </span>
            )}
          </label>
          <label>
            <span>
              密码{isRegister && <small>至少 8 位</small>}
            </span>
            <input
              required
              type="password"
              autoComplete={isRegister ? 'new-password' : 'current-password'}
              minLength={isRegister ? 8 : undefined}
              maxLength={128}
              placeholder={isRegister ? '请设置至少 8 位密码' : '请输入密码'}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          </label>
          {error && (
            <p className="auth-modal-error" role="alert">
              {error}
            </p>
          )}
          <button type="submit" className="auth-modal-submit" disabled={busy}>
            {busy ? '提交中…' : isRegister ? '注册并登录' : '登录'}
          </button>
          <p className="auth-modal-note">
            {isRegister ? '暂不验证邮箱，请妥善记住密码，目前暂不支持找回。' : '还没有账号？可切换到「快速注册」3 秒创建。'}
          </p>
        </form>
      </div>
    </div>
  );
}
