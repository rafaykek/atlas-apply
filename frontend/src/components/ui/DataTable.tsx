import { ArrowDown, ArrowUp, ChevronLeft, ChevronRight, ChevronsUpDown } from "lucide-react";
import { useMemo, type KeyboardEvent, type ReactNode } from "react";
import { cn } from "@/lib/cn";
import { formatNumber } from "@/lib/format";
import { Button } from "./Button";
import { Checkbox } from "./Checkbox";
import { Skeleton } from "./Skeleton";

export type SortOrder = "asc" | "desc";
type Key = string | number;

export interface Column<T> {
  id: string;
  header: ReactNode;
  cell: (row: T) => ReactNode;
  /** CSS width (px number or any CSS length). */
  width?: number | string;
  minWidth?: number;
  align?: "left" | "right" | "center";
  /** Server-side sort key; makes the header clickable. */
  sortKey?: string;
  /** Default order when this column becomes the sort column. */
  sortDefault?: SortOrder;
  className?: string;
  headerClassName?: string;
  hideBelow?: "sm" | "md" | "lg" | "xl" | "2xl";
  title?: string;
}

const hideClass: Record<NonNullable<Column<unknown>["hideBelow"]>, string> = {
  sm: "hidden sm:table-cell",
  md: "hidden md:table-cell",
  lg: "hidden lg:table-cell",
  xl: "hidden xl:table-cell",
  "2xl": "hidden 2xl:table-cell",
};

export interface DataTableProps<T> {
  columns: Column<T>[];
  rows: T[] | undefined;
  rowKey: (row: T) => Key;
  loading?: boolean;
  /** Previous data is shown while refetching (no skeleton flash). */
  fetching?: boolean;
  onRowClick?: (row: T) => void;
  activeKey?: Key | null;
  sort?: { key: string; order: SortOrder } | null;
  onSortChange?: (key: string, order: SortOrder) => void;
  selection?: { selected: Set<Key>; onChange: (next: Set<Key>) => void; isSelectable?: (row: T) => boolean };
  empty?: ReactNode;
  className?: string;
  rowClassName?: (row: T) => string | undefined;
  skeletonRows?: number;
  /** Horizontal padding of first/last cells, to align with page gutters. */
  gutter?: "page" | "tight";
}

export function DataTable<T>({
  columns,
  rows,
  rowKey,
  loading,
  fetching,
  onRowClick,
  activeKey,
  sort,
  onSortChange,
  selection,
  empty,
  className,
  rowClassName,
  skeletonRows = 10,
  gutter = "page",
}: DataTableProps<T>) {
  const selectableRows = useMemo(
    () => (rows ?? []).filter((r) => (selection?.isSelectable ? selection.isSelectable(r) : true)),
    [rows, selection],
  );
  const allSelected =
    !!selection && selectableRows.length > 0 && selectableRows.every((r) => selection.selected.has(rowKey(r)));
  const someSelected = !!selection && selectableRows.some((r) => selection.selected.has(rowKey(r)));

  const toggleAll = () => {
    if (!selection) return;
    const next = new Set(selection.selected);
    if (allSelected) selectableRows.forEach((r) => next.delete(rowKey(r)));
    else selectableRows.forEach((r) => next.add(rowKey(r)));
    selection.onChange(next);
  };

  const padFirst = gutter === "page" ? "first:pl-6" : "first:pl-4";
  const padLast = gutter === "page" ? "last:pr-6" : "last:pr-4";

  const headerCell = (c: Column<T>) => {
    const active = sort && c.sortKey && sort.key === c.sortKey;
    const content = c.sortKey && onSortChange ? (
      <button
        type="button"
        onClick={() => {
          const nextOrder: SortOrder = active ? (sort!.order === "desc" ? "asc" : "desc") : (c.sortDefault ?? "desc");
          onSortChange(c.sortKey!, nextOrder);
        }}
        className={cn(
          "group/sort -mx-1 inline-flex items-center gap-1 rounded px-1 py-0.5 hover:text-fg",
          active && "text-fg",
          c.align === "right" && "flex-row-reverse",
        )}
        title={c.title}
      >
        {c.header}
        {active ? (
          sort!.order === "desc" ? <ArrowDown className="size-3" /> : <ArrowUp className="size-3" />
        ) : (
          <ChevronsUpDown className="size-3 opacity-0 transition-opacity group-hover/sort:opacity-60" />
        )}
      </button>
    ) : (
      <span title={c.title}>{c.header}</span>
    );
    return (
      <th
        key={c.id}
        scope="col"
        aria-sort={active ? (sort!.order === "asc" ? "ascending" : "descending") : undefined}
        style={{ width: c.width, minWidth: c.minWidth }}
        className={cn(
          "sticky top-0 z-[2] h-8 border-b border-line bg-surface px-3 text-xs font-medium whitespace-nowrap text-fg-3",
          padFirst,
          padLast,
          c.align === "right" ? "text-right" : c.align === "center" ? "text-center" : "text-left",
          c.hideBelow && hideClass[c.hideBelow],
          c.headerClassName,
        )}
      >
        {content}
      </th>
    );
  };

  const showSkeleton = loading && !rows;
  const isEmpty = !loading && rows && rows.length === 0;

  return (
    <div className={cn("min-w-0", className)}>
      <table className="w-full border-separate border-spacing-0 text-sm">
        <thead>
          <tr>
            {selection && (
              <th scope="col" className={cn("sticky top-0 z-[2] h-8 w-10 border-b border-line bg-surface pr-0", padFirst)}>
                <Checkbox
                  aria-label={allSelected ? "Deselect all" : "Select all"}
                  checked={allSelected ? true : someSelected ? "indeterminate" : false}
                  onCheckedChange={toggleAll}
                  disabled={selectableRows.length === 0}
                />
              </th>
            )}
            {columns.map(headerCell)}
          </tr>
        </thead>
        <tbody className={cn("transition-opacity duration-200", fetching && !showSkeleton && "opacity-60")}>
          {showSkeleton &&
            Array.from({ length: skeletonRows }).map((_, i) => (
              <tr key={`sk-${i}`}>
                {selection && <td className={cn("h-10 border-b border-line", padFirst)} />}
                {columns.map((c, ci) => (
                  <td
                    key={c.id}
                    className={cn("h-10 border-b border-line px-3", padFirst, padLast, c.hideBelow && hideClass[c.hideBelow])}
                  >
                    <Skeleton className={cn("h-3", ci === 0 ? "w-48 max-w-full" : "w-16", c.align === "right" && "ml-auto")} />
                  </td>
                ))}
              </tr>
            ))}
          {!showSkeleton &&
            rows?.map((row) => {
              const key = rowKey(row);
              const active = activeKey !== undefined && activeKey !== null && key === activeKey;
              const selected = selection?.selected.has(key) ?? false;
              const selectable = selection?.isSelectable ? selection.isSelectable(row) : true;
              const onKeyDown = (e: KeyboardEvent<HTMLTableRowElement>) => {
                if (!onRowClick) return;
                if (e.key === "Enter" || (e.key === " " && e.target === e.currentTarget)) {
                  e.preventDefault();
                  onRowClick(row);
                }
              };
              return (
                <tr
                  key={key}
                  tabIndex={onRowClick ? 0 : undefined}
                  onClick={onRowClick ? () => onRowClick(row) : undefined}
                  onKeyDown={onKeyDown}
                  aria-selected={selection ? selected : undefined}
                  data-active={active || undefined}
                  className={cn(
                    "group/row transition-colors duration-75 focus-visible:outline-none",
                    onRowClick && "cursor-pointer",
                    "hover:bg-surface-2/70 focus-visible:bg-surface-2",
                    selected && "bg-accent-soft hover:bg-accent-soft",
                    active && "bg-surface-2 shadow-[inset_2px_0_0_var(--accent)]",
                    rowClassName?.(row),
                  )}
                >
                  {selection && (
                    <td className={cn("h-10 w-10 border-b border-line pr-0", padFirst)}>
                      <Checkbox
                        aria-label="Select row"
                        checked={selected}
                        disabled={!selectable}
                        onCheckedChange={() => {
                          const next = new Set(selection.selected);
                          if (selected) next.delete(key);
                          else next.add(key);
                          selection.onChange(next);
                        }}
                      />
                    </td>
                  )}
                  {columns.map((c) => (
                    <td
                      key={c.id}
                      className={cn(
                        "h-10 border-b border-line px-3 align-middle text-fg",
                        padFirst,
                        padLast,
                        c.align === "right" ? "text-right" : c.align === "center" ? "text-center" : "text-left",
                        c.hideBelow && hideClass[c.hideBelow],
                        c.className,
                      )}
                    >
                      {c.cell(row)}
                    </td>
                  ))}
                </tr>
              );
            })}
        </tbody>
      </table>
      {isEmpty && empty}
    </div>
  );
}

export function Pagination({
  page,
  pageSize,
  total,
  onPage,
  className,
  noun = "results",
}: {
  page: number;
  pageSize: number;
  total: number;
  onPage: (p: number) => void;
  className?: string;
  noun?: string;
}) {
  const pages = Math.max(1, Math.ceil(total / pageSize));
  const from = total === 0 ? 0 : (page - 1) * pageSize + 1;
  const to = Math.min(total, page * pageSize);
  return (
    <div className={cn("flex h-11 items-center justify-between gap-3 border-t border-line bg-surface px-6 text-xs text-fg-3", className)}>
      <span className="tnum">
        {total === 0 ? `No ${noun}` : `${formatNumber(from)}–${formatNumber(to)} of ${formatNumber(total)} ${noun}`}
      </span>
      {pages > 1 && (
        <div className="flex items-center gap-1">
          <span className="tnum mr-2">
            Page {page} of {pages}
          </span>
          <Button size="xs" icon variant="secondary" aria-label="Previous page" disabled={page <= 1} onClick={() => onPage(page - 1)}>
            <ChevronLeft />
          </Button>
          <Button size="xs" icon variant="secondary" aria-label="Next page" disabled={page >= pages} onClick={() => onPage(page + 1)}>
            <ChevronRight />
          </Button>
        </div>
      )}
    </div>
  );
}
