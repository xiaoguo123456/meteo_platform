import { useCallback, useEffect, useRef, useState } from 'react';
import { RequestError, fetchJson, mutateJson } from './net';
import './feedback-widget.css';

type Category = 'bug' | 'data' | 'feature' | 'quota';
type FeedbackTab = 'submit' | 'mine';
type FeedbackStatus = 'open' | 'planned' | 'resolved' | 'archived';
type MascotMood = 'idle' | 'hover' | 'dragging' | 'open' | 'celebrate';

type MyFeedbackMessage = {
  id: number;
  feedback_id: number;
  sender_role: 'user' | 'admin';
  body: string;
  has_screenshot: boolean;
  screenshot_url: string | null;
  created_at: string;
};

type MyFeedbackItem = {
  id: number;
  category: Category;
  category_label: string;
  message: string;
  page: string;
  page_label: string;
  has_screenshot: boolean;
  screenshot_url: string | null;
  status: FeedbackStatus;
  status_label: string;
  admin_reply: string;
  replied_at: string;
  reply_read_at: string;
  unread: boolean;
  message_count?: number;
  reply_count?: number;
  followup_count?: number;
  last_message_role?: 'user' | 'admin';
  last_message_preview?: string;
  last_message_at?: string;
  can_followup?: boolean;
  messages?: MyFeedbackMessage[];
  created_at: string;
  updated_at: string;
};

type MyFeedbackResponse = {
  total: number;
  unread_count: number;
  has_contact_qr?: boolean;
  contact_qr_url?: string | null;
  items: MyFeedbackItem[];
};

type CompressedShot = {
  dataUrl: string;
  sizeKb: number;
  width: number;
  height: number;
  format: string;
};

type DockPos = {
  x: number;
  y: number;
};

type Props = {
  page: string;
  email?: string | null;
  globeOffset?: boolean;
  onRequireLogin?: () => void;
  onRequireRegister?: () => void;
  onAuthExpired?: () => void;
};

function formatFbTime(iso: string): string {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(5, 16).replace('T', ' ');
  const parts = new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Shanghai',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  }).formatToParts(d);
  const get = (t: string) => parts.find((p) => p.type === t)?.value ?? '';
  return `${get('month')}-${get('day')} ${get('hour')}:${get('minute')}`;
}

const POS_STORAGE_KEY = 'qc_fb_dock_pos_v1';
const EDGE_PAD = 12;
const TOP_SAFE = 68;
const DRAG_THRESHOLD_PX = 6;

const CATEGORIES: { id: Category; label: string; placeholder: string }[] = [
  {
    id: 'bug',
    label: '问题报错',
    placeholder: '请描述遇到的问题、报错文案或复现步骤（支持直接 Ctrl+V / ⌘V 粘贴截图）…',
  },
  {
    id: 'data',
    label: '数据纠错',
    placeholder: '请写明涉及的场站名 / 城市 / 省份与日期，以及发现的数据偏差…',
  },
  {
    id: 'feature',
    label: '功能建议',
    placeholder: '希望新增什么功能、数据源、指标或导出格式？欢迎畅所欲言…',
  },
  {
    id: 'quota',
    label: '提额与合作',
    placeholder: '请简单说明你的使用场景、预计调用规模或合作意向，并留下联系方式以便回复…',
  },
];

const MAX_ENCODED_BYTES = 560 * 1024;

function dataUrlByteSize(dataUrl: string): number {
  const idx = dataUrl.indexOf(',');
  if (idx < 0) return dataUrl.length;
  const b64 = dataUrl.slice(idx + 1);
  return Math.floor((b64.length * 3) / 4);
}

function clampPos(x: number, y: number, w: number, h: number): DockPos {
  const maxX = Math.max(EDGE_PAD, window.innerWidth - w - EDGE_PAD);
  const maxY = Math.max(TOP_SAFE, window.innerHeight - h - EDGE_PAD);
  return {
    x: Math.round(Math.min(Math.max(EDGE_PAD, x), maxX)),
    y: Math.round(Math.min(Math.max(TOP_SAFE, y), maxY)),
  };
}

function readSavedPos(): DockPos | null {
  try {
    const raw = localStorage.getItem(POS_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<DockPos>;
    if (typeof parsed.x === 'number' && typeof parsed.y === 'number' && Number.isFinite(parsed.x) && Number.isFinite(parsed.y)) {
      return clampPos(parsed.x, parsed.y, 126, 108);
    }
  } catch {
    // 忽略隐私模式存储限制
  }
  return null;
}

async function compressScreenshotFile(file: File): Promise<CompressedShot> {
  if (!file.type.startsWith('image/')) {
    throw new Error('请选择图片文件（PNG / JPG / WebP）');
  }
  const objectUrl = URL.createObjectURL(file);
  try {
    const img = await new Promise<HTMLImageElement>((resolve, reject) => {
      const el = new Image();
      el.onload = () => resolve(el);
      el.onerror = () => reject(new Error('图片读取失败，请重试'));
      el.src = objectUrl;
    });

    const attempts: [number, number][] = [
      [1600, 0.84],
      [1400, 0.72],
      [1120, 0.64],
      [900, 0.56],
    ];

    for (const [maxSide, quality] of attempts) {
      const scale = Math.min(1, maxSide / Math.max(img.naturalWidth || 1, img.naturalHeight || 1));
      const w = Math.max(1, Math.round(img.naturalWidth * scale));
      const h = Math.max(1, Math.round(img.naturalHeight * scale));
      const canvas = document.createElement('canvas');
      canvas.width = w;
      canvas.height = h;
      const ctx = canvas.getContext('2d');
      if (!ctx) throw new Error('浏览器不支持截图压缩');
      ctx.fillStyle = '#ffffff';
      ctx.fillRect(0, 0, w, h);
      ctx.drawImage(img, 0, 0, w, h);

      let url = canvas.toDataURL('image/webp', quality);
      let fmt = 'WebP';
      if (!url.startsWith('data:image/webp')) {
        url = canvas.toDataURL('image/jpeg', quality);
        fmt = 'JPG';
      }
      const bytes = dataUrlByteSize(url);
      if (bytes <= MAX_ENCODED_BYTES) {
        return {
          dataUrl: url,
          sizeKb: Math.max(1, Math.round(bytes / 1024)),
          width: w,
          height: h,
          format: fmt,
        };
      }
    }
    throw new Error('截图体积过大，请裁剪关键区域后再粘贴或上传');
  } finally {
    URL.revokeObjectURL(objectUrl);
  }
}

/** 晴川观象原创吉祥物「晴小川」：融合白云、暖阳与旋转小风车元素，支持眨眼、眼神跟随与拖拽动态表情 */
function QingChuanMascot({
  mood,
  faceRef,
  tiltDeg,
}: {
  mood: MascotMood;
  faceRef: React.RefObject<SVGGElement>;
  tiltDeg: number;
}) {
  const isHappy = mood === 'hover' || mood === 'celebrate';
  const isDragging = mood === 'dragging';

  return (
    <div
      className={`fb-mascot mood-${mood}`}
      style={tiltDeg ? { transform: `rotate(${tiltDeg.toFixed(1)}deg) scale(1.05)` } : undefined}
      aria-hidden="true"
    >
      <svg className="fb-mascot-svg" viewBox="0 0 96 78" fill="none">
        <defs>
          <linearGradient id="qcCloudFill" x1="18" y1="16" x2="78" y2="70" gradientUnits="userSpaceOnUse">
            <stop offset="0%" stopColor="#FFFFFF" />
            <stop offset="68%" stopColor="#F2F7FF" />
            <stop offset="100%" stopColor="#DCEBFF" />
          </linearGradient>
          <linearGradient id="qcSunGrad" x1="56" y1="6" x2="78" y2="28" gradientUnits="userSpaceOnUse">
            <stop offset="0%" stopColor="#FFD447" />
            <stop offset="100%" stopColor="#FF8A00" />
          </linearGradient>
          <filter id="qcSoftShadow" x="-12%" y="-12%" width="124%" height="130%">
            <feDropShadow dx="0" dy="3" stdDeviation="2.4" floodColor="#165DFF" floodOpacity="0.18" />
          </filter>
        </defs>

        {/* 提交成功时的星光庆祝 */}
        {mood === 'celebrate' && (
          <g className="fb-mascot-sparkles">
            <path d="M12 18l2-4 2 4 4 2-4 2-2 4-2-4-4-2 4-2Z" fill="#FFB800" />
            <path d="M82 14l1.5-3 1.5 3 3 1.5-3 1.5-1.5 3-1.5-3-3-1.5 3-1.5Z" fill="#165DFF" />
            <circle cx="84" cy="34" r="2.2" fill="#00B42A" />
          </g>
        )}

        {/* 右上暖阳小太阳（缓慢微动） */}
        <g className="fb-mascot-sun">
          <circle cx="67" cy="21" r="10.5" fill="url(#qcSunGrad)" />
          <g stroke="#FFB800" strokeWidth="2.1" strokeLinecap="round">
            <line x1="67" y1="5.5" x2="67" y2="8" />
            <line x1="78" y1="10" x2="76.2" y2="11.8" />
            <line x1="82.5" y1="21" x2="80" y2="21" />
            <line x1="56" y1="10" x2="57.8" y2="11.8" />
          </g>
        </g>

        {/* 左上新能源小风车嫩芽（持续轻柔旋转） */}
        <g className="fb-mascot-turbine">
          <path d="M31 24 Q28 16 26 12" stroke="#165DFF" strokeWidth="2.2" strokeLinecap="round" />
          <g className="fb-mascot-blades">
            <path d="M26 12 C24 5.5 27.5 3.5 28.5 7.5 C29 9.6 27.4 11.2 26 12Z" fill="#4080FF" />
            <path d="M26 12 C32 10.5 34.5 14 30.8 15.6 C28.8 16.4 27 14 26 12Z" fill="#165DFF" />
            <path d="M26 12 C20.5 15 18 11.8 21.5 9.8 C23.3 8.8 24.8 10.5 26 12Z" fill="#7AB3FF" />
            <circle cx="26" cy="12" r="2" fill="#FFFFFF" stroke="#165DFF" strokeWidth="1.2" />
          </g>
        </g>

        {/* 主体圆润小云朵身体 */}
        <g filter="url(#qcSoftShadow)">
          <path
            d="M27 65 H69 C78.5 65 84.5 58.2 84.5 49.5 C84.5 41.8 79.2 35.6 72 34.6 C70.5 23.2 60.8 15.2 48.6 15.2 C38.5 15.2 29.8 21.2 26.4 30.2 C18.2 31.2 12.2 38 12.2 46.8 C12.2 57 18.6 65 27 65 Z"
            fill="url(#qcCloudFill)"
            stroke="#165DFF"
            strokeWidth="2.2"
            strokeLinejoin="round"
          />
          {/* 顶部柔和高光 */}
          <path
            d="M36 22.5 C41 19.2 48.5 18.8 54.5 20.8"
            stroke="#FFFFFF"
            strokeWidth="3"
            strokeLinecap="round"
            opacity="0.9"
          />
        </g>

        {/* 表情区（通过 DOM ref 直接驱动眼神轻移，避免 60Hz 触发 React 重渲染） */}
        <g ref={faceRef} transform="translate(0, 0)">
          {/* 腮红 */}
          <ellipse cx="30.5" cy="49.5" rx="4.4" ry="2.6" fill="#FF9CAB" opacity={isHappy ? '0.78' : '0.52'} />
          <ellipse cx="65.5" cy="49.5" rx="4.4" ry="2.6" fill="#FF9CAB" opacity={isHappy ? '0.78' : '0.52'} />

          {/* 眼睛 */}
          {isHappy ? (
            <g stroke="#142850" strokeWidth="2.4" strokeLinecap="round" fill="none">
              <path d="M33.5 43.5 Q37.5 38.5 41.5 43.5" />
              <path d="M54.5 43.5 Q58.5 38.5 62.5 43.5" />
            </g>
          ) : isDragging ? (
            <g>
              <circle cx="37.5" cy="42.5" r="4.4" fill="#142850" />
              <circle cx="58.5" cy="42.5" r="4.4" fill="#142850" />
              <circle cx="39" cy="41" r="1.6" fill="#FFFFFF" />
              <circle cx="60" cy="41" r="1.6" fill="#FFFFFF" />
            </g>
          ) : (
            <g className="fb-mascot-eyes">
              <circle cx="37.5" cy="43" r="3.7" fill="#142850" />
              <circle cx="58.5" cy="43" r="3.7" fill="#142850" />
              <circle cx="38.8" cy="41.6" r="1.35" fill="#FFFFFF" />
              <circle cx="59.8" cy="41.6" r="1.35" fill="#FFFFFF" />
            </g>
          )}

          {/* 嘴巴 */}
          {isDragging ? (
            <ellipse cx="48" cy="51.2" rx="3.1" ry="3.6" fill="#FF7D8E" stroke="#142850" strokeWidth="1.6" />
          ) : isHappy ? (
            <path d="M43 49.5 Q48 55.2 53 49.5" stroke="#142850" strokeWidth="2.2" strokeLinecap="round" fill="none" />
          ) : (
            <path d="M44.2 50.2 Q48 53.6 51.8 50.2" stroke="#142850" strokeWidth="2.1" strokeLinecap="round" fill="none" />
          )}
        </g>

        {/* 搭在下方「反馈建议」按钮上沿的两只小云爪（让吉祥物和按钮真正连成一体） */}
        <g className="fb-mascot-paws">
          <ellipse cx="33" cy="67.5" rx="6.5" ry="4.4" fill="#FFFFFF" stroke="#165DFF" strokeWidth="2" />
          <ellipse cx="63" cy="67.5" rx="6.5" ry="4.4" fill="#FFFFFF" stroke="#165DFF" strokeWidth="2" />
        </g>
      </svg>
    </div>
  );
}

export default function FeedbackWidget({
  page,
  email,
  globeOffset,
  onRequireLogin,
  onRequireRegister,
  onAuthExpired,
}: Props) {
  const [open, setOpen] = useState(false);
  const [activeTab, setActiveTab] = useState<FeedbackTab>('submit');
  const [category, setCategory] = useState<Category>('feature');
  const [message, setMessage] = useState('');
  const [contact, setContact] = useState('');
  const [contactTouched, setContactTouched] = useState(false);
  const [honeypot, setHoneypot] = useState('');
  const [shot, setShot] = useState<CompressedShot | null>(null);
  const [shotBusy, setShotBusy] = useState(false);
  const [draggingFile, setDraggingFile] = useState(false);
  const [previewModal, setPreviewModal] = useState<{ url: string; caption?: string } | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');
  const [submittedId, setSubmittedId] = useState<number | null>(null);

  // 登录用户的站内反馈、连续对话与开发者微信二维码状态
  const [myItems, setMyItems] = useState<MyFeedbackItem[]>([]);
  const [myTotal, setMyTotal] = useState(0);
  const [unreadCount, setUnreadCount] = useState(0);
  const [contactQrUrl, setContactQrUrl] = useState<string | null>(null);
  const [myLoading, setMyLoading] = useState(false);
  const [myLoaded, setMyLoaded] = useState(false);
  const [myError, setMyError] = useState('');
  const [sessionNewIds, setSessionNewIds] = useState<number[]>([]);
  const [selectedThreadId, setSelectedThreadId] = useState<number | null>(null);
  const [followupText, setFollowupText] = useState('');
  const [followupShot, setFollowupShot] = useState<CompressedShot | null>(null);
  const [followupShotBusy, setFollowupShotBusy] = useState(false);
  const [followupSending, setFollowupSending] = useState(false);
  const [followupError, setFollowupError] = useState('');

  // 吉祥物位置、拖拽与微交互状态
  const [dockPos, setDockPos] = useState<DockPos | null>(() => readSavedPos());
  const [isDraggingDock, setIsDraggingDock] = useState(false);
  const [isHoveringDock, setIsHoveringDock] = useState(false);
  const [tiltDeg, setTiltDeg] = useState(0);
  const [popoverPlace, setPopoverPlace] = useState<{ side: 'left' | 'right'; vertical: 'above' | 'below' }>({
    side: 'right',
    vertical: 'above',
  });

  const rootRef = useRef<HTMLDivElement>(null);
  const dockRef = useRef<HTMLButtonElement>(null);
  const faceRef = useRef<SVGGElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const chatListRef = useRef<HTMLDivElement>(null);
  const followupInputRef = useRef<HTMLTextAreaElement>(null);
  const followupFileRef = useRef<HTMLInputElement>(null);
  const myFetchSeqRef = useRef(0);
  const lastMyFetchAtRef = useRef(0);
  const markingReadRef = useRef(false);
  const dragRef = useRef<{
    pointerId: number;
    startClientX: number;
    startClientY: number;
    lastClientX: number;
    originX: number;
    originY: number;
    width: number;
    height: number;
    moved: boolean;
  } | null>(null);
  const swallowNextClickRef = useRef(false);

  const selectedThread = selectedThreadId !== null ? myItems.find((it) => it.id === selectedThreadId) ?? null : null;

  const loadMyFeedback = useCallback(async (opts?: { silent?: boolean }) => {
    if (!email) return;
    const seq = ++myFetchSeqRef.current;
    if (!opts?.silent) {
      setMyLoading(true);
      setMyError('');
    }
    try {
      const res = await fetchJson<MyFeedbackResponse>('/api/feedback/mine?limit=50', {
        cache: 'no-store',
        retries: opts?.silent ? 0 : 1,
        timeout: 12000,
      });
      if (seq !== myFetchSeqRef.current) return;
      lastMyFetchAtRef.current = Date.now();
      setMyItems(res.items || []);
      setMyTotal(res.total || 0);
      setUnreadCount(res.unread_count || 0);
      setContactQrUrl(res.has_contact_qr && res.contact_qr_url ? res.contact_qr_url : null);
      setMyLoaded(true);
      setMyError('');
    } catch (err) {
      if (seq !== myFetchSeqRef.current) return;
      if (!opts?.silent) {
        setMyError(err instanceof Error ? err.message : '加载我的反馈失败');
      }
    } finally {
      if (seq === myFetchSeqRef.current && !opts?.silent) {
        setMyLoading(false);
      }
    }
  }, [email]);

  const markThreadRead = useCallback(async (threadId: number) => {
    if (!email || markingReadRef.current) return;
    markingReadRef.current = true;
    setSessionNewIds((prev) => (prev.includes(threadId) ? prev : [...prev, threadId]));
    setMyItems((prev) => prev.map((it) => (it.id === threadId ? { ...it, unread: false } : it)));
    setUnreadCount((prev) => Math.max(0, prev - 1));
    try {
      const res = await mutateJson<{ ok: boolean; unread_count: number }>('/api/feedback/mine/read', {
        method: 'POST',
        body: { ids: [threadId] },
        timeout: 10000,
      });
      if (typeof res.unread_count === 'number') {
        setUnreadCount(res.unread_count);
      }
    } catch {
      // 忽略瞬时网络波动，下次打开时重新同步
    } finally {
      markingReadRef.current = false;
    }
  }, [email]);

  // 登录态切换：自动预填联系方式、拉取未读回复与微信二维码状态，或登出后清理私有状态
  useEffect(() => {
    if (email) {
      if (!contactTouched) {
        setContact(email);
      }
      void loadMyFeedback({ silent: true });
    } else {
      myFetchSeqRef.current += 1;
      lastMyFetchAtRef.current = 0;
      setMyItems([]);
      setMyTotal(0);
      setUnreadCount(0);
      setContactQrUrl(null);
      setMyLoaded(false);
      setMyError('');
      setSessionNewIds([]);
      setSelectedThreadId(null);
      setFollowupText('');
      setFollowupShot(null);
      setFollowupError('');
      setActiveTab('submit');
      if (!contactTouched) {
        setContact('');
      }
    }
  }, [email, contactTouched, loadMyFeedback]);

  // 登录用户切回标签页或驻留期间定时检查新回复红点
  useEffect(() => {
    if (!email) return;
    const onVisibility = () => {
      if (document.visibilityState === 'visible' && Date.now() - lastMyFetchAtRef.current > 60_000) {
        void loadMyFeedback({ silent: true });
      }
    };
    const timer = window.setInterval(() => {
      if (document.visibilityState === 'visible' && !open) {
        void loadMyFeedback({ silent: true });
      }
    }, 180_000);
    document.addEventListener('visibilitychange', onVisibility);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', onVisibility);
    };
  }, [email, open, loadMyFeedback]);

  // 切换到「我的反馈」时拉取最新列表
  useEffect(() => {
    if (open && activeTab === 'mine' && email) {
      void loadMyFeedback({ silent: false });
    }
  }, [open, activeTab, email, loadMyFeedback]);

  // 点进某条未读对话后按工单维度自动标记已读
  useEffect(() => {
    if (open && activeTab === 'mine' && email && !myLoading && selectedThread && selectedThread.unread) {
      void markThreadRead(selectedThread.id);
    }
  }, [open, activeTab, email, myLoading, selectedThread, markThreadRead]);

  // 打开对话或发送/收到新消息时自动滚到底部
  useEffect(() => {
    if (open && activeTab === 'mine' && selectedThread && chatListRef.current) {
      chatListRef.current.scrollTop = chatListRef.current.scrollHeight;
    }
  }, [open, activeTab, selectedThread?.id, selectedThread?.messages?.length]);

  // 收起弹窗后清空本次会话的「新回复」临时高亮
  useEffect(() => {
    if (!open && sessionNewIds.length > 0) {
      setSessionNewIds([]);
    }
  }, [open, sessionNewIds.length]);

  // 窗口缩放时自动把被拖走过的吉祥物限制回可见区域内
  useEffect(() => {
    const onResize = () => {
      setDockPos((prev) => {
        if (!prev) return null;
        const rect = dockRef.current?.getBoundingClientRect();
        return clampPos(prev.x, prev.y, rect?.width || 126, rect?.height || 108);
      });
    };
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, []);

  // 桌面端轻量眼神跟随指针：直接写入 SVG <g> transform，零 React 重渲染
  useEffect(() => {
    const resetFace = () => {
      faceRef.current?.setAttribute('transform', 'translate(0, 0)');
    };
    if (open || isDraggingDock) {
      resetFace();
      return;
    }
    let rafId = 0;
    let lastClientX = 0;
    let lastClientY = 0;
    const onPointerMove = (e: PointerEvent) => {
      if (e.pointerType !== 'mouse' || document.hidden) return;
      lastClientX = e.clientX;
      lastClientY = e.clientY;
      if (rafId) return;
      rafId = window.requestAnimationFrame(() => {
        rafId = 0;
        const rect = dockRef.current?.getBoundingClientRect();
        const face = faceRef.current;
        if (!rect || !face) return;
        const cx = rect.left + rect.width / 2;
        const cy = rect.top + 32;
        const dx = lastClientX - cx;
        const dy = lastClientY - cy;
        const dist = Math.hypot(dx, dy) || 1;
        const strength = Math.min(1, dist / 220);
        const ox = (dx / dist) * 2.2 * strength;
        const oy = (dy / dist) * 1.5 * strength;
        face.setAttribute('transform', `translate(${ox.toFixed(1)}, ${oy.toFixed(1)})`);
      });
    };
    window.addEventListener('pointermove', onPointerMove, { passive: true });
    return () => {
      window.removeEventListener('pointermove', onPointerMove);
      if (rafId) window.cancelAnimationFrame(rafId);
      resetFace();
    };
  }, [open, isDraggingDock]);

  // 根据吉祥物当前位置智能计算弹窗展开方向（左/右、上/下），保证拖到哪边都不会被截断
  const syncPopoverPlacement = useCallback(() => {
    const rect = dockRef.current?.getBoundingClientRect();
    if (!rect) return;
    const centerX = rect.left + rect.width / 2;
    const side: 'left' | 'right' = centerX < window.innerWidth * 0.45 ? 'left' : 'right';
    const spaceAbove = rect.top - TOP_SAFE;
    const spaceBelow = window.innerHeight - rect.bottom - EDGE_PAD;
    const vertical: 'above' | 'below' = spaceAbove < 460 && spaceBelow > spaceAbove ? 'below' : 'above';
    setPopoverPlace({ side, vertical });
  }, []);

  useEffect(() => {
    if (open) {
      syncPopoverPlacement();
    }
  }, [open, dockPos, syncPopoverPlacement]);

  useEffect(() => {
    if (open && email && activeTab === 'submit' && submittedId === null) {
      const id = window.setTimeout(() => textareaRef.current?.focus(), 60);
      return () => window.clearTimeout(id);
    }
  }, [open, email, activeTab, submittedId]);

  const handleImageFile = useCallback(async (file: File | null | undefined) => {
    if (!file) return;
    setError('');
    setShotBusy(true);
    try {
      const compressed = await compressScreenshotFile(file);
      setShot(compressed);
    } catch (e) {
      setError(e instanceof Error ? e.message : '截图处理失败');
    } finally {
      setShotBusy(false);
    }
  }, []);

  const handleFollowupImageFile = useCallback(async (file: File | null | undefined) => {
    if (!file) return;
    setFollowupError('');
    setFollowupShotBusy(true);
    try {
      const compressed = await compressScreenshotFile(file);
      setFollowupShot(compressed);
    } catch (e) {
      setFollowupError(e instanceof Error ? e.message : '截图处理失败');
    } finally {
      setFollowupShotBusy(false);
    }
  }, []);

  // Esc 收起预览大图或弹窗
  useEffect(() => {
    if (!open && !previewModal) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        if (previewModal) setPreviewModal(null);
        else setOpen(false);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, previewModal]);

  // 支持全局 Ctrl+V / ⌘V 直接粘贴剪贴板截图（提交表单与对话追问均可用）
  const canPasteSubmit = open && Boolean(email) && activeTab === 'submit' && submittedId === null;
  const canPasteFollowup =
    open && Boolean(email) && activeTab === 'mine' && Boolean(selectedThread?.can_followup);

  useEffect(() => {
    if (!canPasteSubmit && !canPasteFollowup) return;
    const onPaste = (e: ClipboardEvent) => {
      const items = e.clipboardData?.items;
      if (!items) return;
      for (let i = 0; i < items.length; i += 1) {
        const it = items[i];
        if (it.kind === 'file' && it.type.startsWith('image/')) {
          const f = it.getAsFile();
          if (f) {
            e.preventDefault();
            if (canPasteFollowup) void handleFollowupImageFile(f);
            else void handleImageFile(f);
            return;
          }
        }
      }
    };
    window.addEventListener('paste', onPaste);
    return () => window.removeEventListener('paste', onPaste);
  }, [canPasteSubmit, canPasteFollowup, handleImageFile, handleFollowupImageFile]);

  // 拖拽手势：支持自由拖动到屏幕任意位置，并与点击展开干净区分
  const onDockPointerDown = (e: React.PointerEvent<HTMLButtonElement>) => {
    if (e.button !== 0 && e.pointerType === 'mouse') return;
    const rect = dockRef.current?.getBoundingClientRect();
    if (!rect) return;
    dragRef.current = {
      pointerId: e.pointerId,
      startClientX: e.clientX,
      startClientY: e.clientY,
      lastClientX: e.clientX,
      originX: rect.left,
      originY: rect.top,
      width: rect.width,
      height: rect.height,
      moved: false,
    };
    e.currentTarget.setPointerCapture(e.pointerId);
  };

  const onDockPointerMove = (e: React.PointerEvent<HTMLButtonElement>) => {
    const st = dragRef.current;
    if (!st || st.pointerId !== e.pointerId) return;
    const dx = e.clientX - st.startClientX;
    const dy = e.clientY - st.startClientY;
    if (!st.moved && Math.hypot(dx, dy) >= DRAG_THRESHOLD_PX) {
      st.moved = true;
      setIsDraggingDock(true);
    }
    if (!st.moved) return;
    const vx = e.clientX - st.lastClientX;
    st.lastClientX = e.clientX;
    setTiltDeg(Math.max(-14, Math.min(14, vx * 0.85)));
    const next = clampPos(st.originX + dx, st.originY + dy, st.width, st.height);
    setDockPos(next);
  };

  const finishDrag = (e: React.PointerEvent<HTMLButtonElement>) => {
    const st = dragRef.current;
    if (!st || st.pointerId !== e.pointerId) return;
    dragRef.current = null;
    if (e.currentTarget.hasPointerCapture(e.pointerId)) {
      e.currentTarget.releasePointerCapture(e.pointerId);
    }
    if (st.moved) {
      swallowNextClickRef.current = true;
      window.setTimeout(() => {
        swallowNextClickRef.current = false;
      }, 60);
      setIsDraggingDock(false);
      setTiltDeg(0);
      const finalPos = clampPos(
        st.originX + (e.clientX - st.startClientX),
        st.originY + (e.clientY - st.startClientY),
        st.width,
        st.height,
      );
      setDockPos(finalPos);
      try {
        localStorage.setItem(POS_STORAGE_KEY, JSON.stringify(finalPos));
      } catch {
        // ignore
      }
    }
  };

  const onDockClick = () => {
    if (swallowNextClickRef.current) return;
    syncPopoverPlacement();
    setOpen((prev) => {
      const next = !prev;
      if (next && email && unreadCount > 0) {
        setActiveTab('mine');
        const unreadThreads = myItems.filter((it) => it.unread);
        if (unreadThreads.length === 1) {
          setSelectedThreadId(unreadThreads[0].id);
        } else {
          setSelectedThreadId(null);
        }
      }
      return next;
    });
  };

  const openQrPreview = () => {
    if (!contactQrUrl) return;
    setPreviewModal({
      url: contactQrUrl,
      caption: '微信扫一扫或长按识别，添加开发者为好友',
    });
  };

  const currentCat = CATEGORIES.find((c) => c.id === category) ?? CATEGORIES[2];

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!email) {
      onRequireLogin?.();
      return;
    }
    const trimmed = message.trim();
    if (trimmed.length < 2) {
      setError('请至少输入 2 个字的反馈内容');
      textareaRef.current?.focus();
      return;
    }
    setSubmitting(true);
    setError('');
    try {
      const res = await mutateJson<{ ok: boolean; id: number }>('/api/feedback', {
        method: 'POST',
        body: {
          category,
          message: trimmed,
          contact: contact.trim(),
          page,
          page_url: `${window.location.pathname}${window.location.search}${window.location.hash}`.slice(0, 512),
          viewport: `${window.innerWidth}x${window.innerHeight}`,
          screenshot: shot?.dataUrl ?? null,
          website: honeypot,
        },
        timeout: 20000,
      });
      setSubmittedId(res.id || 0);
      setMessage('');
      setShot(null);
      setPreviewModal(null);
      void loadMyFeedback({ silent: true });
    } catch (err) {
      if (err instanceof RequestError && err.status === 401) {
        setError('登录状态已失效，请重新登录后再提交');
        onAuthExpired?.();
      } else {
        setError(err instanceof Error ? err.message : '提交失败，请稍后重试');
      }
    } finally {
      setSubmitting(false);
    }
  };

  const handleSendFollowup = async (e?: React.FormEvent) => {
    e?.preventDefault();
    if (!selectedThread || !email) return;
    const trimmed = followupText.trim();
    if (!trimmed) {
      setFollowupError('请输入追问内容');
      followupInputRef.current?.focus();
      return;
    }
    setFollowupSending(true);
    setFollowupError('');
    try {
      const res = await mutateJson<{ ok: boolean; item: MyFeedbackItem }>(
        `/api/feedback/mine/${selectedThread.id}/messages`,
        {
          method: 'POST',
          body: {
            body: trimmed,
            screenshot: followupShot?.dataUrl ?? null,
          },
          timeout: 20000,
        },
      );
      setFollowupText('');
      setFollowupShot(null);
      if (res.item) {
        setMyItems((prev) => {
          const rest = prev.filter((it) => it.id !== res.item.id);
          return [res.item, ...rest];
        });
      } else {
        void loadMyFeedback({ silent: true });
      }
    } catch (err) {
      if (err instanceof RequestError && err.status === 401) {
        setFollowupError('登录状态已失效，请重新登录后继续');
        onAuthExpired?.();
      } else {
        setFollowupError(err instanceof Error ? err.message : '发送失败，请稍后重试');
      }
    } finally {
      setFollowupSending(false);
    }
  };

  const mood: MascotMood = isDraggingDock
    ? 'dragging'
    : submittedId !== null && open && activeTab === 'submit'
      ? 'celebrate'
      : open
        ? 'open'
        : isHoveringDock
          ? 'hover'
          : 'idle';

  const rootStyle: React.CSSProperties | undefined = dockPos
    ? { left: dockPos.x, top: dockPos.y, right: 'auto', bottom: 'auto' }
    : undefined;

  const unreadLabel = unreadCount > 9 ? '9+' : String(unreadCount);

  const wechatQrCard =
    email && contactQrUrl ? (
      <div className="fb-wechat-card">
        <button
          type="button"
          className="fb-wechat-qr-btn"
          title="点击放大二维码"
          onClick={openQrPreview}
        >
          <img src={contactQrUrl} alt="开发者个人微信二维码" loading="lazy" />
        </button>
        <div className="fb-wechat-info">
          <strong>加开发者微信直连</strong>
          <span>扫码添加好友，快速沟通数据问题、功能需求或合作交流</span>
          <button type="button" className="fb-wechat-zoom" onClick={openQrPreview}>
            放大扫码
          </button>
        </div>
      </div>
    ) : null;

  return (
    <>
      <div
        ref={rootRef}
        className={`fb-root ${open ? 'fb-open' : ''} ${globeOffset ? 'fb-globe-offset' : ''} ${dockPos ? 'fb-custom-pos' : ''} ${isDraggingDock ? 'fb-dragging' : ''}`}
        style={rootStyle}
      >
        {open && (
          <section
            className={`fb-popover fb-place-${popoverPlace.side} fb-place-${popoverPlace.vertical}`}
            role="dialog"
            aria-label="问题反馈与建议"
          >
            <header className="fb-head">
              <div>
                <h2 className="fb-title">问题反馈与建议</h2>
                <p className="fb-subtitle">
                  {email ? '支持连续多轮对话，开发者回复将第一时间提醒' : '登录后提交，便于接收开发者站内回复'}
                </p>
              </div>
              <button
                type="button"
                className="fb-close"
                aria-label="收起反馈窗口"
                onClick={() => setOpen(false)}
              >
                <svg viewBox="0 0 16 16" fill="none" aria-hidden="true">
                  <path d="M4 4l8 8M12 4L4 12" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
                </svg>
              </button>
            </header>

            {email && (
              <div className="fb-tabs" role="tablist" aria-label="反馈窗口页签">
                <button
                  type="button"
                  role="tab"
                  aria-selected={activeTab === 'submit'}
                  className={`fb-tab ${activeTab === 'submit' ? 'active' : ''}`}
                  onClick={() => setActiveTab('submit')}
                >
                  提交反馈
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={activeTab === 'mine'}
                  className={`fb-tab ${activeTab === 'mine' ? 'active' : ''}`}
                  onClick={() => {
                    setActiveTab('mine');
                    setSelectedThreadId(null);
                  }}
                >
                  <span>我的反馈</span>
                  {unreadCount > 0 ? (
                    <span className="fb-tab-dot" aria-label={`${unreadCount} 条未读回复`}>
                      {unreadLabel}
                    </span>
                  ) : myTotal > 0 ? (
                    <span className="fb-tab-count">{myTotal}</span>
                  ) : null}
                </button>
              </div>
            )}

            {!email ? (
              email === undefined ? (
                <div className="fb-mine-state">正在检查登录状态…</div>
              ) : (
                <div className="fb-login-gate">
                  <div className="fb-login-icon" aria-hidden="true">
                    <svg viewBox="0 0 24 24" fill="none">
                      <path
                        d="M5 6.8A2.8 2.8 0 0 1 7.8 4h8.4A2.8 2.8 0 0 1 19 6.8v6.9a2.8 2.8 0 0 1-2.8 2.8h-4.7l-3.8 3a.6.6 0 0 1-.97-.47V16.5H7.8A2.8 2.8 0 0 1 5 13.7V6.8Z"
                        stroke="currentColor"
                        strokeWidth="1.8"
                        strokeLinejoin="round"
                      />
                      <path d="M9 9.5h6M9 12.7h3.8" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" />
                    </svg>
                  </div>
                  <h3>登录后即可提交反馈</h3>
                  <p>为确保每一条问题都能收到开发者回复，请先登录账号。登录后还支持连续对话追踪并可扫码添加开发者微信。</p>
                  <div className="fb-login-actions">
                    <button
                      type="button"
                      className="fb-btn-primary"
                      onClick={() => onRequireLogin?.()}
                    >
                      立即登录
                    </button>
                    {onRequireRegister && (
                      <button
                        type="button"
                        className="fb-btn-secondary"
                        onClick={() => onRequireRegister()}
                      >
                        免费注册
                      </button>
                    )}
                  </div>
                </div>
              )
            ) : activeTab === 'mine' ? (
              selectedThread ? (
                <div className="fb-thread">
                  <div className="fb-thread-head">
                    <button
                      type="button"
                      className="fb-thread-back"
                      onClick={() => {
                        setSelectedThreadId(null);
                        setFollowupText('');
                        setFollowupShot(null);
                        setFollowupError('');
                      }}
                    >
                      <svg viewBox="0 0 16 16" width="14" height="14" fill="none" aria-hidden="true">
                        <path d="M10 3.5L5.5 8 10 12.5" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
                      </svg>
                      <span>全部反馈</span>
                    </button>
                    <div className="fb-thread-meta">
                      <span className="fb-mine-id">#{selectedThread.id}</span>
                      <span className="fb-mine-cat">{selectedThread.category_label}</span>
                      <span className={`fb-mine-status is-${selectedThread.status}`}>{selectedThread.status_label}</span>
                    </div>
                  </div>

                  <div ref={chatListRef} className="fb-chat-list">
                    {/* 首条用户反馈 */}
                    <div className="fb-bubble-row is-user">
                      <div className="fb-bubble-meta">
                        <strong>我</strong>
                        <time>{formatFbTime(selectedThread.created_at)}</time>
                      </div>
                      <div className="fb-bubble">
                        <p>{selectedThread.message}</p>
                        {selectedThread.page_label && selectedThread.page_label !== '未记录' && (
                          <span className="fb-bubble-page">来自：{selectedThread.page_label}</span>
                        )}
                        {selectedThread.has_screenshot && selectedThread.screenshot_url && (
                          <button
                            type="button"
                            className="fb-mine-shot-link"
                            onClick={() => setPreviewModal({ url: selectedThread.screenshot_url! })}
                          >
                            查看附带截图
                          </button>
                        )}
                      </div>
                    </div>

                    {/* 后续连续对话明细 */}
                    {(selectedThread.messages ?? []).map((msg, idx, arr) => {
                      const isAdminMsg = msg.sender_role === 'admin';
                      const isLastAdmin =
                        isAdminMsg &&
                        arr.reduce((acc, m, i) => (m.sender_role === 'admin' ? i : acc), -1) === idx;
                      const showFresh =
                        isLastAdmin && (selectedThread.unread || sessionNewIds.includes(selectedThread.id));
                      return (
                        <div key={msg.id} className={`fb-bubble-row ${isAdminMsg ? 'is-admin' : 'is-user'}`}>
                          <div className="fb-bubble-meta">
                            <strong>{isAdminMsg ? '开发者' : '我'}</strong>
                            <time>{formatFbTime(msg.created_at)}</time>
                            {showFresh && <span className="fb-mine-new-pill">新回复</span>}
                          </div>
                          <div className="fb-bubble">
                            <p>{msg.body}</p>
                            {msg.has_screenshot && msg.screenshot_url && (
                              <button
                                type="button"
                                className="fb-mine-shot-link"
                                onClick={() => setPreviewModal({ url: msg.screenshot_url! })}
                              >
                                查看附带截图
                              </button>
                            )}
                          </div>
                        </div>
                      );
                    })}

                    {(selectedThread.messages ?? []).length === 0 && (
                      <div className="fb-chat-waiting">
                        已收到你的反馈，开发者回复后会直接出现在这里；也可以在下方继续补充信息
                      </div>
                    )}
                  </div>

                  {selectedThread.can_followup !== false ? (
                    <form className="fb-followup-form" onSubmit={handleSendFollowup}>
                      <input
                        ref={followupFileRef}
                        type="file"
                        accept="image/png,image/jpeg,image/webp"
                        className="fb-file-input"
                        onChange={(e) => {
                          const f = e.target.files?.[0];
                          e.target.value = '';
                          if (f) void handleFollowupImageFile(f);
                        }}
                      />
                      {followupShot && (
                        <div className="fb-followup-shot">
                          <img src={followupShot.dataUrl} alt="追问截图预览" />
                          <span>{followupShot.format} · {followupShot.sizeKb} KB</span>
                          <button
                            type="button"
                            className="fb-shot-remove"
                            onClick={() => setFollowupShot(null)}
                          >
                            移除
                          </button>
                        </div>
                      )}
                      <textarea
                        ref={followupInputRef}
                        className="fb-followup-textarea"
                        rows={2}
                        maxLength={1500}
                        disabled={followupSending}
                        value={followupText}
                        onChange={(e) => {
                          setFollowupText(e.target.value);
                          if (followupError) setFollowupError('');
                        }}
                        onKeyDown={(e) => {
                          if ((e.metaKey || e.ctrlKey) && e.key === 'Enter' && !followupSending && followupText.trim()) {
                            e.preventDefault();
                            void handleSendFollowup();
                          }
                        }}
                        placeholder="继续追问或补充说明（支持 Ctrl+V 粘贴截图，Ctrl+Enter 发送）…"
                      />
                      {followupError && <div className="fb-error" role="alert">{followupError}</div>}
                      <div className="fb-followup-bar">
                        <button
                          type="button"
                          className="fb-followup-img-btn"
                          disabled={followupShotBusy || followupSending}
                          onClick={() => followupFileRef.current?.click()}
                        >
                          <svg viewBox="0 0 18 18" width="14" height="14" fill="none" aria-hidden="true">
                            <rect x="2.2" y="3.2" width="13.6" height="11.6" rx="2.2" stroke="currentColor" strokeWidth="1.4" />
                            <circle cx="6.4" cy="7.2" r="1.2" fill="currentColor" />
                            <path d="M3.5 13l3.4-3.3 2.5 2.4 2.1-2 3 2.9" stroke="currentColor" strokeWidth="1.35" strokeLinecap="round" strokeLinejoin="round" />
                          </svg>
                          <span>{followupShotBusy ? '压缩中…' : '附截图'}</span>
                        </button>
                        <button
                          type="submit"
                          className="fb-followup-send"
                          disabled={followupSending || followupShotBusy || !followupText.trim()}
                        >
                          {followupSending ? '发送中…' : '发送追问'}
                        </button>
                      </div>
                    </form>
                  ) : (
                    <div className="fb-thread-locked">
                      该对话已归档或达到消息上限，如需继续反馈请切换至「提交反馈」新建一条。
                    </div>
                  )}
                </div>
              ) : (
                <div className="fb-mine">
                  <div className="fb-mine-topbar">
                    <span className="fb-mine-summary">
                      {myTotal > 0 ? `共 ${myTotal} 条记录 · 点击可连续对话` : '反馈对话记录'}
                    </span>
                    {contactQrUrl && (
                      <button type="button" className="fb-wechat-pill" onClick={openQrPreview}>
                        加开发者微信
                      </button>
                    )}
                  </div>
                  {myLoading && !myLoaded ? (
                    <div className="fb-mine-state">正在加载你的反馈记录…</div>
                  ) : myError ? (
                    <div className="fb-mine-state is-error">
                      <p>{myError}</p>
                      <button
                        type="button"
                        className="fb-btn-secondary fb-mine-retry"
                        onClick={() => void loadMyFeedback({ silent: false })}
                      >
                        重新加载
                      </button>
                    </div>
                  ) : myItems.length === 0 ? (
                    <div className="fb-mine-empty">
                      <p>你还没有提交过反馈</p>
                      <span>发现数据偏差或想要新功能？随时告诉我们</span>
                      <button
                        type="button"
                        className="fb-btn-primary fb-mine-go-btn"
                        onClick={() => {
                          setSubmittedId(null);
                          setActiveTab('submit');
                        }}
                      >
                        去提一条反馈
                      </button>
                    </div>
                  ) : (
                    <div className="fb-mine-list">
                      {myItems.map((item) => {
                        const isUnread = item.unread;
                        const turns = item.message_count ?? 1 + (item.messages?.length ?? 0);
                        const hasThreadMsgs = (item.messages?.length ?? 0) > 0;
                        return (
                          <button
                            key={item.id}
                            type="button"
                            className={`fb-mine-card-btn${isUnread ? ' is-fresh' : ''}`}
                            onClick={() => {
                              setFollowupText('');
                              setFollowupShot(null);
                              setFollowupError('');
                              setSelectedThreadId(item.id);
                            }}
                          >
                            <div className="fb-mine-card-head">
                              <div className="fb-mine-badges">
                                <span className="fb-mine-id">#{item.id}</span>
                                <span className="fb-mine-cat">{item.category_label}</span>
                                <span className={`fb-mine-status is-${item.status}`}>{item.status_label}</span>
                                {isUnread && <span className="fb-mine-new-pill">新回复</span>}
                              </div>
                              <time className="fb-mine-time">
                                {formatFbTime(item.last_message_at || item.created_at)}
                              </time>
                            </div>

                            <p className="fb-mine-msg-clamp">{item.message}</p>

                            {hasThreadMsgs && item.last_message_preview ? (
                              <p className="fb-mine-preview">
                                <strong>{item.last_message_role === 'admin' ? '开发者：' : '我：'}</strong>
                                {item.last_message_preview}
                              </p>
                            ) : (
                              <div className="fb-mine-pending">
                                {item.status === 'planned'
                                  ? '已列入处理计划，点进可继续补充'
                                  : '已收到，开发者查看后会在这里回复你'}
                              </div>
                            )}

                            <div className="fb-mine-card-foot">
                              <span>{turns > 1 ? `共 ${turns} 条对话` : '等待首条回复'}</span>
                              <span className="fb-mine-open-hint">查看 / 追问 →</span>
                            </div>
                          </button>
                        );
                      })}
                    </div>
                  )}
                </div>
              )
            ) : submittedId !== null ? (
              <div className="fb-success">
                <div className="fb-success-icon" aria-hidden="true">
                  <svg viewBox="0 0 24 24" fill="none">
                    <path d="M5 12.5l4.5 4.5L19 7.5" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" />
                  </svg>
                </div>
                <h3>已收到你的反馈{submittedId > 0 ? ` (#${submittedId})` : ''}</h3>
                <p>开发者回复后这里会亮起红点提醒，你也可以在「我的反馈」里随时追问补充。</p>
                <div className="fb-success-actions">
                  <button
                    type="button"
                    className="fb-btn-secondary"
                    onClick={() => {
                      const targetId = submittedId > 0 ? submittedId : null;
                      setSubmittedId(null);
                      setActiveTab('mine');
                      setSelectedThreadId(targetId);
                    }}
                  >
                    查看对话记录
                  </button>
                  <button type="button" className="fb-btn-primary" onClick={() => { setOpen(false); setSubmittedId(null); }}>
                    完成关闭
                  </button>
                </div>
                {wechatQrCard && <div style={{ width: '100%', marginTop: 10, textAlign: 'left' }}>{wechatQrCard}</div>}
              </div>
            ) : (
              <form className="fb-form" onSubmit={handleSubmit}>
                <input
                  type="text"
                  name="website"
                  value={honeypot}
                  onChange={(e) => setHoneypot(e.target.value)}
                  tabIndex={-1}
                  autoComplete="off"
                  className="fb-hp"
                  aria-hidden="true"
                />

                <div className="fb-cats" role="radiogroup" aria-label="反馈类型">
                  {CATEGORIES.map((c) => (
                    <button
                      key={c.id}
                      type="button"
                      role="radio"
                      aria-checked={category === c.id}
                      className={`fb-cat ${category === c.id ? 'active' : ''}`}
                      onClick={() => setCategory(c.id)}
                    >
                      {c.label}
                    </button>
                  ))}
                </div>

                <div className="fb-field">
                  <textarea
                    ref={textareaRef}
                    className="fb-textarea"
                    rows={4}
                    maxLength={1500}
                    value={message}
                    onChange={(e) => {
                      setMessage(e.target.value);
                      if (error) setError('');
                    }}
                    placeholder={currentCat.placeholder}
                    required
                  />
                  <span className="fb-count">{message.length} / 1500</span>
                </div>

                <div
                  className={`fb-shot-box ${draggingFile ? 'dragging' : ''} ${shot ? 'has-shot' : ''}`}
                  onDragOver={(e) => {
                    e.preventDefault();
                    setDraggingFile(true);
                  }}
                  onDragLeave={() => setDraggingFile(false)}
                  onDrop={(e) => {
                    e.preventDefault();
                    setDraggingFile(false);
                    const file = e.dataTransfer.files?.[0];
                    if (file) void handleImageFile(file);
                  }}
                >
                  <input
                    ref={fileInputRef}
                    type="file"
                    accept="image/png,image/jpeg,image/webp"
                    className="fb-file-input"
                    onChange={(e) => {
                      const f = e.target.files?.[0];
                      e.target.value = '';
                      if (f) void handleImageFile(f);
                    }}
                  />
                  {shot ? (
                    <div className="fb-shot-preview">
                      <button
                        type="button"
                        className="fb-shot-thumb-btn"
                        title="点击查看大图"
                        onClick={() => setPreviewModal({ url: shot.dataUrl })}
                      >
                        <img src={shot.dataUrl} alt="待提交截图预览" className="fb-shot-thumb" />
                      </button>
                      <div className="fb-shot-meta">
                        <strong>已附带截图</strong>
                        <span>{shot.format} · {shot.width}×{shot.height} · {shot.sizeKb} KB</span>
                      </div>
                      <button
                        type="button"
                        className="fb-shot-remove"
                        onClick={() => setShot(null)}
                      >
                        移除
                      </button>
                    </div>
                  ) : (
                    <button
                      type="button"
                      className="fb-shot-trigger"
                      disabled={shotBusy}
                      onClick={() => fileInputRef.current?.click()}
                    >
                      <svg viewBox="0 0 18 18" fill="none" aria-hidden="true">
                        <rect x="2.2" y="3.2" width="13.6" height="11.6" rx="2.2" stroke="currentColor" strokeWidth="1.4" />
                        <circle cx="6.4" cy="7.2" r="1.2" fill="currentColor" />
                        <path d="M3.5 13l3.4-3.3 2.5 2.4 2.1-2 3 2.9" stroke="currentColor" strokeWidth="1.35" strokeLinecap="round" strokeLinejoin="round" />
                      </svg>
                      <span>{shotBusy ? '正在压缩截图…' : '粘贴截图 (Ctrl+V / ⌘V) 或点击上传图片'}</span>
                    </button>
                  )}
                </div>

                <input
                  type="text"
                  className="fb-input"
                  maxLength={120}
                  value={contact}
                  onChange={(e) => {
                    setContact(e.target.value);
                    setContactTouched(true);
                  }}
                  placeholder="邮箱或微信号（选填，便于回复处理结果）"
                />

                {error && <div className="fb-error" role="alert">{error}</div>}

                <button type="submit" className="fb-submit" disabled={submitting || shotBusy}>
                  {submitting ? '正在提交…' : '提交反馈'}
                </button>

                {wechatQrCard}
              </form>
            )}
          </section>
        )}

        <button
          ref={dockRef}
          type="button"
          className={`fb-dock ${open ? 'open' : ''} ${isDraggingDock ? 'dragging' : ''} ${!open && unreadCount > 0 ? 'has-unread' : ''}`}
          aria-expanded={open}
          aria-label={
            open
              ? '收起反馈建议窗口（可拖动移动）'
              : unreadCount > 0
                ? `打开反馈建议窗口，有 ${unreadCount} 条未读回复（可拖动移动）`
                : '打开反馈建议窗口（可拖动移动）'
          }
          title={unreadCount > 0 ? `有 ${unreadCount} 条新回复 · 点击查看` : '点击提交反馈 · 按住可拖动移动'}
          onPointerDown={onDockPointerDown}
          onPointerMove={onDockPointerMove}
          onPointerUp={finishDrag}
          onPointerCancel={finishDrag}
          onMouseEnter={() => setIsHoveringDock(true)}
          onMouseLeave={() => setIsHoveringDock(false)}
          onClick={onDockClick}
        >
          {!open && !isDraggingDock && (
            <span className="fb-dock-hint" aria-hidden="true">
              {unreadCount > 0 ? `有 ${unreadCount} 条新回复 · 点我查看` : '可拖动 · 点我反馈'}
            </span>
          )}
          <QingChuanMascot mood={mood} faceRef={faceRef} tiltDeg={tiltDeg} />
          <span className="fb-pill">
            {open ? (
              <svg className="fb-pill-icon" viewBox="0 0 16 16" fill="none" aria-hidden="true">
                <path d="M4 4l8 8M12 4L4 12" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
              </svg>
            ) : (
              <svg className="fb-pill-icon" viewBox="0 0 18 18" fill="none" aria-hidden="true">
                <path
                  d="M3.6 4.8A2 2 0 0 1 5.6 2.8h6.8a2 2 0 0 1 2 2v5.8a2 2 0 0 1-2 2H8.1l-3 2.4a.5.5 0 0 1-.82-.39V12.6H5.6a2 2 0 0 1-2-2V4.8Z"
                  stroke="currentColor"
                  strokeWidth="1.6"
                  strokeLinejoin="round"
                />
                <path d="M6.6 6.8h4.8M6.6 9.3h3" stroke="currentColor" strokeWidth="1.45" strokeLinecap="round" />
              </svg>
            )}
            <span className="fb-pill-label">{open ? '收起反馈' : '反馈建议'}</span>
            {!open && unreadCount > 0 && (
              <span className="fb-unread-badge" aria-hidden="true">
                {unreadLabel}
              </span>
            )}
          </span>
        </button>
      </div>

      {previewModal && (
        <div
          className="fb-lightbox"
          role="dialog"
          aria-label={previewModal.caption ? '开发者微信二维码预览' : '截图预览'}
          onClick={() => setPreviewModal(null)}
        >
          <div className="fb-lightbox-inner" onClick={(e) => e.stopPropagation()}>
            <img src={previewModal.url} alt={previewModal.caption || '截图大图预览'} />
            {previewModal.caption && <p className="fb-lightbox-caption">{previewModal.caption}</p>}
            <button type="button" className="fb-lightbox-close" onClick={() => setPreviewModal(null)}>
              关闭预览
            </button>
          </div>
        </div>
      )}
    </>
  );
}
