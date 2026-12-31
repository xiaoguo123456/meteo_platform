import { useCallback, useEffect, useState } from 'react';
import CustomSelect, { type CustomSelectOption } from './CustomSelect';
import { AdminConfirmModal } from './admin/AdminModal';
import { fetchJson, mutateJson } from './net';

type WebhookRow = {
  id: number;
  name: string;
  channel_type: 'feishu' | 'dingtalk' | 'wecom' | 'generic_json';
  url_masked: string;
  enabled: boolean;
  push_hour: number;
  push_minute: number;
  last_sent_date: string;
  last_status: string;
  last_error: string;
  updated_at: string;
};

type PushLogRow = {
  id: number;
  webhook_id: number;
  webhook_name: string;
  channel_type: string;
  target_date: string;
  trigger_type: string;
  ok: boolean;
  http_status: number | null;
  message: string;
  sent_at: string;
};

const CHANNEL_LABEL: Record<WebhookRow['channel_type'], string> = {
  feishu: '飞书群机器人',
  dingtalk: '钉钉机器人',
  wecom: '企业微信机器人',
  generic_json: '通用 JSON Webhook',
};

const CHANNEL_OPTIONS: CustomSelectOption[] = [
  { value: 'feishu', label: '飞书群机器人', dotColor: '#165dff' },
  { value: 'dingtalk', label: '钉钉机器人', dotColor: '#0089ff' },
  { value: 'wecom', label: '企业微信机器人', dotColor: '#00b42a' },
  { value: 'generic_json', label: '通用 JSON', dotColor: '#722ed1' },
];

const HOUR_OPTIONS: CustomSelectOption[] = Array.from({ length: 24 }, (_, h) => {
  const s = String(h).padStart(2, '0');
  return { value: String(h), label: `${s} 时` };
});

const MINUTE_OPTIONS: CustomSelectOption[] = Array.from({ length: 60 }, (_, m) => {
  const s = String(m).padStart(2, '0');
  return { value: String(m), label: `${s} 分` };
});

export default function AdminBriefingWebhooksCard() {
  const [hooks, setHooks] = useState<WebhookRow[]>([]);
  const [logs, setLogs] = useState<PushLogRow[]>([]);
  const [loading, setLoading] = useState(true);
  const [name, setName] = useState('');
  const [channelType, setChannelType] = useState<WebhookRow['channel_type']>('feishu');
  const [url, setUrl] = useState('');
  const [pushHour, setPushHour] = useState(8);
  const [pushMinute, setPushMinute] = useState(0);
  const [saving, setSaving] = useState(false);
  const [testingId, setTestingId] = useState<number | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<WebhookRow | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [aiRunning, setAiRunning] = useState(false);
  const [notice, setNotice] = useState<{ ok: boolean; text: string } | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await fetchJson<{ webhooks: WebhookRow[]; logs: PushLogRow[] }>('/api/admin/briefing/webhooks', {
        cache: 'no-store',
        timeout: 15000,
      });
      setHooks(res.webhooks || []);
      setLogs(res.logs || []);
    } catch (e) {
      setNotice({ ok: false, text: `读取 Webhook 配置失败：${(e as Error).message}` });
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const handleRunAiIntel = async () => {
    setAiRunning(true);
    setNotice(null);
    try {
      const res = await mutateJson<{
        ok: boolean;
        briefing_ai_ready?: boolean;
        briefing_target_date?: string;
        anomalies_attributed?: number;
      }>('/api/admin/ai-intel/run?scope=all&force=true', {
        method: 'POST',
        timeout: 90000,
      });
      const brTxt = res.briefing_ai_ready
        ? `晨报策略已更新（${res.briefing_target_date || ''}）`
        : '晨报策略未生成（请检查 LLM 配置）';
      setNotice({
        ok: Boolean(res.briefing_ai_ready || (res.anomalies_attributed ?? 0) > 0),
        text: `${brTxt}；新增异常日归因 ${res.anomalies_attributed ?? 0} 条`,
      });
    } catch (e) {
      setNotice({ ok: false, text: (e as Error).message });
    } finally {
      setAiRunning(false);
    }
  };

  const handleCreate = async () => {
    if (!name.trim() || !url.trim()) {
      setNotice({ ok: false, text: '请填写推送通道名称与 HTTPS Webhook 地址' });
      return;
    }
    setSaving(true);
    setNotice(null);
    try {
      await mutateJson('/api/admin/briefing/webhooks', {
        method: 'POST',
        body: {
          name: name.trim(),
          channel_type: channelType,
          url: url.trim(),
          enabled: true,
          push_hour: pushHour,
          push_minute: pushMinute,
        },
        timeout: 15000,
      });
      setName('');
      setUrl('');
      setNotice({ ok: true, text: 'Webhook 通道已保存，将按设定北京时间每日自动推送盘前交易晨报' });
      await load();
    } catch (e) {
      setNotice({ ok: false, text: (e as Error).message });
    } finally {
      setSaving(false);
    }
  };

  const handleToggle = async (h: WebhookRow) => {
    setNotice(null);
    try {
      await mutateJson('/api/admin/briefing/webhooks', {
        method: 'POST',
        body: {
          id: h.id,
          name: h.name,
          channel_type: h.channel_type,
          url: h.url_masked,
          enabled: !h.enabled,
          push_hour: h.push_hour,
          push_minute: h.push_minute,
        },
        timeout: 15000,
      });
      await load();
    } catch (e) {
      setNotice({ ok: false, text: (e as Error).message });
    }
  };

  const confirmDelete = async () => {
    if (!deleteTarget) return;
    setDeleting(true);
    setNotice(null);
    try {
      await mutateJson(`/api/admin/briefing/webhooks/${deleteTarget.id}`, { method: 'DELETE', timeout: 15000 });
      setDeleteTarget(null);
      setNotice({ ok: true, text: '已删除 Webhook 推送通道' });
      await load();
    } catch (e) {
      setNotice({ ok: false, text: (e as Error).message });
    } finally {
      setDeleting(false);
    }
  };

  const handleTest = async (id: number) => {
    setTestingId(id);
    setNotice(null);
    try {
      const res = await mutateJson<{ ok: boolean; message: string }>(`/api/admin/briefing/webhooks/${id}/test`, {
        method: 'POST',
        timeout: 30000,
      });
      setNotice({ ok: res.ok, text: res.message });
      await load();
    } catch (e) {
      setNotice({ ok: false, text: (e as Error).message });
    } finally {
      setTestingId(null);
    }
  };

  return (
    <div className="admin-card">
      <div className="admin-card-head">
        <h2 className="admin-card-title">每日 08:00 盘前交易晨报 · Webhook 自动推送管理</h2>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          <button type="button" className="admin-btn" onClick={() => void handleRunAiIntel()} disabled={aiRunning}>
            {aiRunning ? '生成中…' : '更新 AI 晨报与归因'}
          </button>
          <button type="button" className="admin-btn" onClick={() => void load()} disabled={loading}>
            刷新状态
          </button>
        </div>
      </div>

      {notice && (
        <div className={notice.ok ? 'admin-notice' : 'admin-error'} style={{ marginBottom: 12 }}>
          {notice.text}
        </div>
      )}

      <div className="admin-webhook-form">
        <input
          className="admin-input"
          placeholder="通道名称（如 交易团队飞书）"
          value={name}
          onChange={(e) => setName(e.target.value)}
        />
        <CustomSelect
          ariaLabel="选择推送通道类型"
          searchable={false}
          menuMinWidth={168}
          value={channelType}
          onChange={(v) => setChannelType(v as WebhookRow['channel_type'])}
          options={CHANNEL_OPTIONS}
        />
        <input
          className="admin-input"
          placeholder="https://open.feishu.cn/open-apis/bot/v2/hook/..."
          value={url}
          onChange={(e) => setUrl(e.target.value)}
        />
        <div className="admin-webhook-time">
          <span>每日</span>
          <CustomSelect
            className="admin-webhook-time-select"
            size="sm"
            ariaLabel="推送小时"
            searchable
            searchPlaceholder="搜小时…"
            menuMinWidth={96}
            value={String(pushHour)}
            onChange={(v) => setPushHour(Number(v))}
            options={HOUR_OPTIONS}
          />
          <span>:</span>
          <CustomSelect
            className="admin-webhook-time-select"
            size="sm"
            ariaLabel="推送分钟"
            searchable
            searchPlaceholder="搜分钟…"
            menuMinWidth={96}
            value={String(pushMinute)}
            onChange={(v) => setPushMinute(Number(v))}
            options={MINUTE_OPTIONS}
          />
          <span>CST</span>
        </div>
        <button type="button" className="admin-btn admin-btn-primary" onClick={() => void handleCreate()} disabled={saving}>
          {saving ? '保存中…' : '新增推送通道'}
        </button>
      </div>

      <div className="admin-table-wrap">
        <table className="admin-table">
          <thead>
            <tr>
              <th>通道名称</th>
              <th>类型</th>
              <th>脱敏地址</th>
              <th>每日时刻</th>
              <th>状态 / 最近推送</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            {hooks.length > 0 ? (
              hooks.map((h) => (
                <tr key={h.id}>
                  <td>
                    <strong>{h.name}</strong>
                  </td>
                  <td>{CHANNEL_LABEL[h.channel_type]}</td>
                  <td className="admin-mono">{h.url_masked}</td>
                  <td className="admin-mono">
                    {String(h.push_hour).padStart(2, '0')}:{String(h.push_minute).padStart(2, '0')} CST
                  </td>
                  <td>
                    <span className={`admin-badge admin-badge-dot ${h.enabled ? 'admin-badge-green' : 'admin-badge-gray'}`}>
                      {h.enabled ? '已启用' : '已暂停'}
                    </span>
                    {h.last_sent_date && (
                      <span className="admin-sub-val" style={{ marginLeft: 8 }}>
                        已发 {h.last_sent_date} ({h.last_status || 'ok'})
                      </span>
                    )}
                  </td>
                  <td>
                    <div className="admin-row-actions">
                      <button
                        type="button"
                        className="admin-btn admin-btn-xs"
                        disabled={testingId === h.id}
                        onClick={() => void handleTest(h.id)}
                      >
                        {testingId === h.id ? '发送中…' : '测试推送'}
                      </button>
                      <button type="button" className="admin-btn admin-btn-xs" onClick={() => void handleToggle(h)}>
                        {h.enabled ? '暂停' : '启用'}
                      </button>
                      <button
                        type="button"
                        className="admin-btn admin-btn-xs admin-btn-danger"
                        onClick={() => setDeleteTarget(h)}
                      >
                        删除
                      </button>
                    </div>
                  </td>
                </tr>
              ))
            ) : (
              <tr>
                <td colSpan={6} className="admin-empty">
                  {loading ? '加载中…' : '暂未配置盘前晨报 Webhook，可在上方添加飞书 / 钉钉 / 企业微信机器人地址'}
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      {logs.length > 0 && (
        <div className="admin-section-divider">
          <div className="admin-field-label" style={{ marginBottom: 8 }}>
            最近推送记录
          </div>
          <div className="admin-table-wrap">
            <table className="admin-table">
              <thead>
                <tr>
                  <th>时间</th>
                  <th>通道</th>
                  <th>目标交易日</th>
                  <th>方式</th>
                  <th>结果</th>
                </tr>
              </thead>
              <tbody>
                {logs.slice(0, 8).map((lg) => (
                  <tr key={lg.id}>
                    <td>{lg.sent_at}</td>
                    <td>{lg.webhook_name}</td>
                    <td className="admin-mono">{lg.target_date}</td>
                    <td>{lg.trigger_type === 'scheduled' ? '定时 08:00' : '手动测试'}</td>
                    <td>
                      <span className={`admin-badge admin-badge-dot ${lg.ok ? 'admin-badge-green' : 'admin-badge-red'}`}>
                        {lg.ok ? '成功' : '失败'}
                      </span>{' '}
                      <span className="admin-sub-val">{lg.message}</span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      <AdminConfirmModal
        open={Boolean(deleteTarget)}
        title="确认删除推送通道"
        description={
          <>
            确认删除晨报推送通道 <strong>{deleteTarget?.name}</strong> 吗？删除后将不再每日自动推送盘前交易晨报。
          </>
        }
        confirmLabel="确认删除"
        busy={deleting}
        onConfirm={() => void confirmDelete()}
        onClose={() => setDeleteTarget(null)}
      />
    </div>
  );
}
