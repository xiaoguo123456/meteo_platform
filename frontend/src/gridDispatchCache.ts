import type { GridDispatchPayload } from './GridDispatchPanel';

// 独立导出调度前端内存缓存，便于 PowerOutlook / PriceNexusSection 按需懒加载 GridDispatchPanel 而不拖入整包 JS/CSS。
export const gridDispatchClientCache = new Map<string, GridDispatchPayload>();
