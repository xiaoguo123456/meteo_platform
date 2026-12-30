import CustomSelect from '../CustomSelect';

const DEFAULT_PAGE_SIZE_OPTIONS = [20, 50, 100];

function buildPageNumbers(current: number, totalPages: number): (number | 'ellipsis')[] {
  if (totalPages <= 7) {
    return Array.from({ length: totalPages }, (_, i) => i + 1);
  }
  const pages: (number | 'ellipsis')[] = [1];
  const left = Math.max(2, current - 1);
  const right = Math.min(totalPages - 1, current + 1);

  if (left > 2) pages.push('ellipsis');
  for (let p = left; p <= right; p += 1) {
    pages.push(p);
  }
  if (right < totalPages - 1) pages.push('ellipsis');
  pages.push(totalPages);
  return pages;
}

export default function AdminPagination({
  page,
  totalPages,
  total,
  pageSize,
  onPageChange,
  onPageSizeChange,
  pageSizeOptions = DEFAULT_PAGE_SIZE_OPTIONS,
  unitLabel = '条',
  disabled = false,
}: {
  page: number;
  totalPages: number;
  total: number;
  pageSize: number;
  onPageChange: (nextPage: number) => void;
  onPageSizeChange?: (nextSize: number) => void;
  pageSizeOptions?: number[];
  unitLabel?: string;
  disabled?: boolean;
}) {
  const safeTotalPages = Math.max(1, totalPages);
  const safePage = Math.max(1, Math.min(page, safeTotalPages));
  const pageNums = buildPageNumbers(safePage, safeTotalPages);

  return (
    <div className="admin-ledger-pager" role="navigation" aria-label="列表分页">
      <div className="admin-sub-val">
        共 {total.toLocaleString('zh-CN')} {unitLabel} · 第 {safePage} / {safeTotalPages} 页
      </div>
      <div className="admin-pager-controls">
        {onPageSizeChange && (
          <CustomSelect
            size="sm"
            ariaLabel="每页条数"
            align="right"
            menuMinWidth={116}
            value={String(pageSize)}
            disabled={disabled}
            onChange={(v) => onPageSizeChange(Number(v))}
            options={pageSizeOptions.map((n) => ({ value: String(n), label: `${n} 条/页` }))}
          />
        )}
        <button
          type="button"
          className="admin-btn admin-btn-xs"
          disabled={disabled || safePage <= 1}
          onClick={() => onPageChange(1)}
        >
          首页
        </button>
        <button
          type="button"
          className="admin-btn admin-btn-xs"
          disabled={disabled || safePage <= 1}
          onClick={() => onPageChange(safePage - 1)}
        >
          上一页
        </button>
        {safeTotalPages > 1 && (
          <div className="admin-pager-pages">
            {pageNums.map((item, idx) =>
              item === 'ellipsis' ? (
                <span key={`e-${idx}`} className="admin-pager-ellipsis" aria-hidden="true">
                  …
                </span>
              ) : (
                <button
                  key={item}
                  type="button"
                  className={`admin-pager-num${item === safePage ? ' active' : ''}`}
                  aria-current={item === safePage ? 'page' : undefined}
                  disabled={disabled || item === safePage}
                  onClick={() => onPageChange(item)}
                >
                  {item}
                </button>
              ),
            )}
          </div>
        )}
        <button
          type="button"
          className="admin-btn admin-btn-xs"
          disabled={disabled || safePage >= safeTotalPages}
          onClick={() => onPageChange(safePage + 1)}
        >
          下一页
        </button>
        <button
          type="button"
          className="admin-btn admin-btn-xs"
          disabled={disabled || safePage >= safeTotalPages}
          onClick={() => onPageChange(safeTotalPages)}
        >
          末页
        </button>
      </div>
    </div>
  );
}
