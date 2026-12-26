import { useCallback, useEffect, useState } from 'react';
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
      setNotice({ ok: true, text: 'Webhook 通道已保存，将按设定北京时间每日自动推送 08:00 交易晨报' });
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

  const handleDelete = async (id: number) => {
    setNotice(null);
    try {
      await mutateJson(`/api/admin/briefing/webhooks/${id}`, { method: 'DELETE', timeout: 15000 });
      setNotice({ ok: true, text: '已删除 Webhook 推送通道' });
      await load();
    } catch (e) {
      setNotice({ ok: false, text: (e as Error).message });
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
    <div className="admin-card" style={{ marginTop: 16 }}>
      <div className="admin-card-head">
        <div>
          <h2 className="admin-card-title">每日 08:00 盘前交易晨报 · Webhook 自动推送管理</h2>
          <p style={{ margin: '4px 0 0', fontSize: 12, color: '#86909c' }}>
            支持飞书 / 钉钉 / 企业微信 / 通用 JSON Webhook（强制 HTTPS + SSRF 防护 + 地址自动脱敏，每日幂等推送绝不重发）
          </p>
        </div>
        <button type="button" className="admin-btn" onClick={() => void load()} disabled={loading}>
          刷新状态
        </button>
      </div>

      {notice && (
        <div
          style={{
            marginBottom: 12,
            padding: '8px 12px',
            borderRadius: 6,
            fontSize: 12,
            background: notice.ok ? '#e8ffea' : '#ffece8',
            color: notice.ok ? '#009a29' : '#cb272d',
          }}
        >
          {notice.text}
        </div>
      )}

      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginBottom: 14, alignItems: 'center' }}>
        <input
          className="admin-input"
          style={{ width: 150 }}
          placeholder="通道名称（如 交易团队飞书）"
          value={name}
          onChange={(e) => setName(e.target.value)}
        />
        <select
          className="admin-input"
          style={{ width: 140 }}
          value={channelType}
          onChange={(e) => setChannelType(e.target.value as WebhookRow['channel_type'])}
        >
          <option value="feishu">飞书群机器人</option>
          <option value="dingtalk">钉钉机器人</option>
          <option value="wecom">企业微信机器人</option>
          <option value="generic_json">通用 JSON</option>
        </select>
        <input
          className="admin-input"
          style={{ flex: 1, minWidth: 220 }}
          placeholder="https://open.feishu.cn/open-apis/bot/v2/hook/..."
          value={url}
          onChange={(e) => setUrl(e.target.value)}
        />
        <label style={{ fontSize: 12, color: '#4e5969', display: 'inline-flex', alignItems: 'center', gap: 4 }}>
          推送时间
          <input
            type="number"
            min={0}
            max={23}
            className="admin-input"
            style={{ width: 54 }}
            value={pushHour}
            onChange={(e) => setPushHour(Number(e.target.value))}
          />
          :
          <input
            type="number"
            min={0}
            max={59}
            className="admin-input"
            style={{ width: 54 }}
            value={pushMinute}
            onChange={(e) => setPushMinute(Number(e.target.value))}
          />
          CST
        </label>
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
                  <td><strong>{h.name}</strong></td>
                  <td>{CHANNEL_LABEL[h.channel_type]}</td>
                  <td style={{ fontFamily: 'monospace', fontSize: 11 }}>{h.url_masked}</td>
                  <td>{String(h.push_hour).padStart(2, '0')}:{String(h.push_minute).padStart(2, '0')} CST</td>
                  <td>
                    <span className={`admin-badge ${h.enabled ? 'admin-badge-green' : 'admin-badge-gray'}`}>
                      {h.enabled ? '已启用' : '已暂停'}
                    </span>
                    {h.last_sent_date && (
                      <small style={{ marginLeft: 6, color: '#86909c' }}>
                        已发 {h.last_sent_date} ({h.last_status || 'ok'})
                      </small>
                    )}
                  </td>
                  <td>
                    <div style={{ display: 'flex', gap: 6 }}>
                      <button
                        type="button"
                        className="admin-btn"
                        disabled={testingId === h.id}
                        onClick={() => void handleTest(h.id)}
                      >
                        {testingId === h.id ? '发送中…' : '测试推送'}
                      </button>
                      <button type="button" className="admin-btn" onClick={() => void handleToggle(h)}>
                        {h.enabled ? '暂停' : '启用'}
                      </button>
                      <button type="button" className="admin-btn" onClick={() => void handleDelete(h.id)}>
                        删除
                      </button>
                    </div>
                  </td>
                </tr>
              ))
            ) : (
              <tr>
                <td colSpan={6} className="admin-empty">
                  {loading ? '加载中…' : '暂未配置盘前晨报 Webhook，可在上方添加飞书/钉钉/企业微信机器人地址'}
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      {logs.length > 0 && (
        <div style={{ marginTop: 14 }}>
          <div style={{ fontSize: 12, fontWeight: 600, color: '#4e5969', marginBottom: 6 }}>最近推送记录</div>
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
                    <td>{lg.target_date}</td>
                    <td>{lg.trigger_type === 'scheduled' ? '定时 08:00' : '手动测试'}</td>
                    <td>
                      <span className={`admin-badge ${lg.ok ? 'admin-badge-green' : 'admin-badge-gray'}`}>
                        {lg.ok ? '成功' : '失败'}
                      </span>{' '}
                      <small style={{ color: '#4e5969' }}>{lg.message}</small>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}
