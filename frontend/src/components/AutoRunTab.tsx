import React, { useMemo } from 'react';
import {
  ArrowUpLeft,
  CheckCircle2,
  CopyCheck,
  GitMerge,
  Layers,
  ListFilter,
  Scale,
  ShieldCheck,
  XCircle,
  Zap,
} from 'lucide-react';
import { AutoRunResponse, KalshiScalingMode, TimeframeMode } from '../types';
import { CollapsibleBox } from './CollapsibleBox';
import { PerpPlaybookPanel } from './PerpPlaybookPanel';
import { ElementCell, ResultBadge, formatPrice } from './TableBadges';

interface Props {
  timeframe?: TimeframeMode;
  activeChainId?: string;
  onSelectChainId?: (chainId: string) => void;
  onSwitchTimeframe?: (next: TimeframeMode, targetDate?: string) => void;
  targetDate: string;
  onChangeTargetDate: (d: string) => void;
  data: AutoRunResponse | null;
  onCopyToManualFilters: () => void;
  customBasePrice?: number | null;
  onChangeCustomBasePrice?: (next: number | null) => void;
  scalingMode?: KalshiScalingMode;
  onChangeScalingMode?: (mode: KalshiScalingMode) => void;
  strikeStep?: number;
  onChangeStrikeStep?: (step: number) => void;
}

export const AutoRunTab: React.FC<Props> = ({
  timeframe = 'daily',
  activeChainId,
  onSelectChainId,
  onSwitchTimeframe,
  targetDate,
  onChangeTargetDate,
  data,
  onCopyToManualFilters,
  customBasePrice = null,
  onChangeCustomBasePrice,
  scalingMode = 'pct',
  onChangeScalingMode,
  strikeStep = 0.25,
  onChangeStrikeStep,
}) => {
  const isWeekly = timeframe === 'weekly';
  const isEnsemble = Boolean(data?.is_ensemble && data?.ensemble);
  const ensMeta = data?.ensemble ?? null;

  const effectiveP0 = useMemo(() => {
    if (customBasePrice !== null && customBasePrice !== undefined && customBasePrice > 0) {
      return customBasePrice;
    }
    return data?.kalshi_targets?.base_price ?? 0;
  }, [customBasePrice, data?.kalshi_targets?.base_price]);

  const appliedStepsCount = useMemo(
    () => (data?.steps || []).filter((s) => s.status === 'APPLIED').length,
    [data?.steps]
  );

  const stepsSummaryPills = data ? (
    isEnsemble && ensMeta ? (
      <>
        <span className="rounded bg-indigo-50 border border-indigo-300 text-indigo-950 px-2 py-0.5 font-extrabold">
          {ensMeta.vote_badge} · {ensMeta.pool_mode === 'aligned' ? 'Aligned' : 'Union'}
        </span>
        <span className="rounded bg-emerald-50 border border-emerald-300 text-emerald-900 px-2 py-0.5 font-bold">
          {ensMeta.included_members_count} از {ensMeta.total_members} عضو در استخر (حذف اشتراک:{' '}
          {ensMeta.deduplicated_overlap_removed})
        </span>
        <span className="rounded bg-slate-900 text-cyan-300 px-2 py-0.5 font-mono font-extrabold ltr-num">
          {data.final_count} {isWeekly ? 'هفته یکتا' : 'همزاد یکتا'} ({data.up_count}U/{data.down_count}D)
        </span>
      </>
    ) : (
      <>
        <span className="rounded bg-emerald-50 border border-emerald-300 text-emerald-900 px-2 py-0.5 font-bold">
          {appliedStepsCount} از {data.steps.length} پله اعمال شد
        </span>
        <span className="rounded bg-slate-900 text-cyan-300 px-2 py-0.5 font-mono font-extrabold ltr-num">
          {data.final_count} {isWeekly ? 'هفته همزاد' : 'همزاد'} ({data.up_count}U/{data.down_count}D)
        </span>
      </>
    )
  ) : null;

  const twinsSummaryPills = data ? (
    <>
      <span className="rounded bg-sky-50 border border-sky-200 text-sky-900 px-2 py-0.5 font-mono font-bold ltr-num">
        N={data.final_count} ({data.up_count} UP / {data.down_count} DOWN)
      </span>
      {isEnsemble && ensMeta && (
        <span className="rounded bg-indigo-50 border border-indigo-200 text-indigo-900 px-2 py-0.5 font-bold">
          Overlap 1..{ensMeta.included_members_count}
        </span>
      )}
      <span
        dir="ltr"
        className={`rounded border px-2 py-0.5 font-mono font-bold ${
          data.predicted_dir === 'UP'
            ? 'bg-emerald-50 border-emerald-300 text-emerald-900'
            : 'bg-rose-50 border-rose-300 text-rose-800'
        }`}
      >
        {data.predicted_dir} {data.win_rate_pct}%
      </span>
    </>
  ) : null;

  return (
    <div className="flex flex-col gap-3">
      {/* Top Auto-Narrowing Summary Strip */}
      <div className="flex flex-wrap items-center justify-between gap-3 p-3.5 bg-white border border-slate-200 rounded-xl shadow-xs text-xs">
        <div className="flex flex-wrap items-center gap-2">
          {isEnsemble ? (
            <GitMerge className="h-4 w-4 text-indigo-700 shrink-0" />
          ) : (
            <Zap className="h-4 w-4 text-cyan-700 shrink-0" />
          )}
          <span className="text-slate-500 font-medium">
            {isEnsemble ? 'فرمول توافقی فعال:' : 'فرمول اولویت:'}
          </span>
          <span
            className={`font-mono font-extrabold px-2 py-0.5 rounded text-[11px] border ${
              isEnsemble
                ? 'bg-indigo-100 text-indigo-950 border-indigo-300'
                : 'bg-cyan-50 text-cyan-950 border-cyan-300'
            }`}
          >
            {data?.method_badge || (isWeekly ? 'AMZN-WEEKLY-RAW-DEFAULT' : 'AMZN-DAILY-90+')}
          </span>

          <span className="inline-flex items-center gap-1 rounded bg-sky-50 border border-sky-200 px-2 py-0.5 text-[11px] font-bold text-sky-800">
            <ShieldCheck className="h-3 w-3 text-sky-600" />
            <span>
              {isWeekly ? 'Week_End' : 'Date'} &lt; {data?.target_date}
            </span>
          </span>

          <span className="text-slate-300">|</span>
          <span dir="ltr" className="font-mono text-emerald-700 font-extrabold">
            UP {data?.up_count ?? 0} (AVG +{(data?.avg_up ?? 0).toFixed(2)}$)
          </span>
          <span className="text-slate-300">/</span>
          <span dir="ltr" className="font-mono text-rose-600 font-extrabold">
            DOWN {data?.down_count ?? 0} (AVG {(data?.avg_down ?? 0).toFixed(2)}$)
          </span>
          <span className="text-slate-300">|</span>
          <span className="text-slate-800 font-bold">
            <b className="font-mono">{data?.final_count ?? 0}</b>{' '}
            {isEnsemble
              ? isWeekly
                ? 'هفته یکتای نهایی اکسل'
                : 'همزاد یکتای نهایی اکسل'
              : isWeekly
              ? 'هفته نهایی اکسل'
              : 'ردیف نهایی اکسل'}
          </span>

          {data && (
            <>
              <span className="text-slate-300">|</span>
              <span className="text-slate-500">
                {isWeekly ? 'سیگنال قطعی هفته:' : 'سیگنال قطعی روز:'}
              </span>
              <ResultBadge dir={data.predicted_dir} />
              <span dir="ltr" className="font-mono font-bold text-slate-700">
                ({data.win_rate_pct}%)
              </span>

              {data.outcome === 'WIN' && (
                <span className="px-2 py-0.5 rounded bg-emerald-100 text-emerald-800 border border-emerald-300 font-mono font-extrabold text-[11px]">
                  ✓ WIN (Actual: {data.actual_dir})
                </span>
              )}
              {data.outcome === 'LOSS' && (
                <span className="px-2 py-0.5 rounded bg-rose-100 text-rose-800 border border-rose-300 font-mono font-extrabold text-[11px]">
                  ✗ LOSS (Actual: {data.actual_dir})
                </span>
              )}
              {data.outcome === 'PENDING' && (
                <span className="px-2 py-0.5 rounded bg-sky-100 text-sky-800 border border-sky-300 font-mono font-extrabold text-[11px]">
                  ⏳ PENDING (پیش‌رو)
                </span>
              )}
            </>
          )}
        </div>

        <button
          type="button"
          disabled={isEnsemble}
          onClick={onCopyToManualFilters}
          className="h-8 px-3 rounded-md bg-sky-700 hover:bg-sky-800 text-white text-xs font-bold flex items-center gap-1.5 shadow-2xs disabled:opacity-40 disabled:cursor-not-allowed"
          title={
            isEnsemble
              ? 'در حالت فرمول توافقی چندپایه، ابتدا با دکمه پرش روی یکی از فرمول‌های عضو سوییچ کنید'
              : 'انتقال پله‌های اعمال‌شده به تب ۱ (Excel AutoFilter)'
          }
        >
          <CopyCheck className="h-3.5 w-3.5" />
          <span>بازکردن همین پله‌ها در فیلتر دستی AutoFilter</span>
        </button>
      </div>

      {/* Deterministic Excel Tie-Break Banner (when UP == DOWN) */}
      {data?.tie_broken_by && (
        <div className="rounded-lg border border-amber-300 bg-amber-50 px-3.5 py-2 text-xs text-amber-950 flex items-center gap-2">
          <Scale className="h-4 w-4 text-amber-700 shrink-0" />
          <span>
            <b>گره‌گشایی قطعی در زیرمجموعه اکسل (بدون حذف {isWeekly ? 'هفته' : 'روز'}):</b>{' '}
            {data.tie_broken_by} ➔ سیگنال نهایی:{' '}
            <b className="font-mono">{data.predicted_dir}</b>
          </span>
        </div>
      )}

      {/* KXAMZNPERP 32-Pattern Fixed Weekly Playbook & Simple Delta Rebalance Panel */}
      <PerpPlaybookPanel
        profileId={data?.profile_id}
        targetDate={targetDate}
        onChangeTargetDate={onChangeTargetDate}
      />

      {/* Box 1: Collapsible Progressive Narrowing Trace Table OR Ensemble Member Status Table */}
      <CollapsibleBox
        storageKey="tab2_narrowing_steps"
        title={
          isEnsemble && ensMeta
            ? `۱. وضعیت اجرای Read-Only اعضای فرمول توافقی (${ensMeta.name} — حذف اشتراک تکراری: ${ensMeta.deduplicated_overlap_removed} از ${ensMeta.raw_twins_sum})`
            : `۱. مراحل باریک‌سازی پله‌به‌پله در محدوده دیتای اکسل (حداقل نمونه مجاز: ${
                data?.min_samples ?? 5
              } ${isWeekly ? 'هفته' : 'ردیف'})`
        }
        icon={
          isEnsemble ? (
            <GitMerge className="h-3.5 w-3.5 text-indigo-700" />
          ) : (
            <ListFilter className="h-3.5 w-3.5 text-sky-700" />
          )
        }
        summaryPills={stepsSummaryPills}
        headerRight={
          <span className="font-mono text-[11px] text-slate-400">{data?.query_ms ?? 0} ms</span>
        }
        bodyClassName="p-0 border-t border-slate-200"
      >
        {isEnsemble && ensMeta ? (
          <div className="overflow-x-auto" data-testid="tab2-ensemble-members-table">
            <table className="w-full text-xs" dir="rtl">
              <thead className="bg-slate-100 border-b border-slate-200 text-slate-600 font-bold">
                <tr>
                  <th className="px-3 py-2 text-right w-14">#</th>
                  <th className="px-3 py-2 text-right">فرمول عضو (Read-Only)</th>
                  <th className="px-3 py-2 text-right">خلاصه پله‌های اعمال‌شده عضو</th>
                  <th className="px-3 py-2 text-center w-28">تنظیمات عضو</th>
                  <th className="px-3 py-2 text-center w-32">رأی و خلوص عضو</th>
                  <th className="px-3 py-2 text-center w-32">همزادهای عضو</th>
                  <th className="px-3 py-2 text-center w-48">وضعیت در استخر نهایی</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {ensMeta.members.map((m) => {
                  const included = m.pool_status === 'INCLUDED';
                  return (
                    <tr
                      key={m.chain_id}
                      data-testid={`tab2-ensemble-member-row-${m.chain_id}`}
                      className={
                        included ? 'bg-white hover:bg-slate-50' : 'bg-rose-50/35 text-slate-500'
                      }
                    >
                      <td className="px-3 py-2 font-mono font-bold text-slate-600">
                        M{m.member_index}
                      </td>
                      <td className="px-3 py-2">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="font-extrabold text-slate-900">{m.short_label}</span>
                          <span className="rounded bg-slate-900 text-amber-300 px-1.5 py-0.2 font-mono text-[10px] font-bold">
                            {m.method_badge}
                          </span>
                          {onSelectChainId && (
                            <button
                              type="button"
                              onClick={() => onSelectChainId(m.chain_id)}
                              className="px-1.5 py-0.2 rounded border border-sky-300 bg-sky-50 hover:bg-sky-100 text-sky-900 text-[10px] font-bold inline-flex items-center gap-0.5"
                            >
                              <span>پرش</span>
                              <ArrowUpLeft className="h-2.5 w-2.5" />
                            </button>
                          )}
                        </div>
                        <div className="text-[11px] text-slate-500 mt-0.5">{m.name}</div>
                      </td>
                      <td className="px-3 py-2 font-mono text-[11px] text-sky-900" dir="ltr">
                        {m.applied_preview}
                      </td>
                      <td className="px-3 py-2 text-center font-mono text-[11px] text-slate-600" dir="ltr">
                        min={m.min_rows ?? m.min_samples} · {m.order_mode}
                      </td>
                      <td className="px-3 py-2 text-center">
                        <div className="inline-flex items-center gap-1.5">
                          <ResultBadge dir={m.predicted_dir} />
                          <span dir="ltr" className="font-mono font-extrabold text-slate-900">
                            {m.confidence_pct.toFixed(1)}%
                          </span>
                        </div>
                      </td>
                      <td className="px-3 py-2 text-center font-mono font-bold text-slate-800" dir="ltr">
                        {m.final_count} ({m.up_count}U/{m.down_count}D)
                      </td>
                      <td className="px-3 py-2 text-center font-bold">
                        {included ? (
                          <span
                            data-testid="member-status-included"
                            className={`inline-flex items-center gap-1 px-2 py-0.5 rounded border text-[11px] font-extrabold ${
                              m.is_aligned
                                ? 'bg-emerald-50 text-emerald-800 border-emerald-300'
                                : 'bg-amber-50 text-amber-900 border-amber-300'
                            }`}
                          >
                            <CheckCircle2 className="h-3 w-3" />
                            <span>
                              {m.is_aligned ? 'INCLUDED (هم‌سو)' : 'INCLUDED (اقلیت در Union)'}
                            </span>
                          </span>
                        ) : (
                          <span
                            data-testid="member-status-excluded"
                            className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-rose-50 text-rose-800 border border-rose-300 text-[11px] font-extrabold"
                          >
                            <XCircle className="h-3 w-3" />
                            <span>EXCLUDED_MINORITY</span>
                          </span>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-xs" dir="rtl">
              <thead className="bg-slate-100 border-b border-slate-200 text-slate-600 font-bold">
                <tr>
                  <th className="px-3 py-2 text-right w-16">مرحله</th>
                  <th className="px-3 py-2 text-right">ستون اولویت</th>
                  <th className="px-3 py-2 text-right">
                    {isWeekly ? 'مقدار هفته هدف / بازه مقید به اکسل' : 'مقدار روز هدف / بازه مقید به اکسل'}
                  </th>
                  <th className="px-3 py-2 text-center w-24">ردیف قبل</th>
                  <th className="px-3 py-2 text-center w-28">ردیف بعد</th>
                  <th className="px-3 py-2 text-center w-40">وضعیت اعمال</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {(data?.steps || []).map((st) => {
                  const applied = st.status === 'APPLIED';
                  return (
                    <tr
                      key={st.step}
                      className={applied ? 'bg-white hover:bg-slate-50' : 'bg-slate-50/60 text-slate-400'}
                    >
                      <td className="px-3 py-2 font-mono font-bold text-slate-600">#{st.step}</td>
                      <td className="px-3 py-2">
                        <span dir="ltr" className="font-mono font-bold text-slate-900">
                          <span className="text-sky-700 mr-1">{st.excel_letter}:</span>
                          {st.name}
                        </span>
                        <span className="text-[11px] text-slate-500 mr-2">({st.persian_label})</span>
                      </td>
                      <td className="px-3 py-2 font-mono font-bold text-sky-800" dir="ltr">
                        {st.applied_value}
                      </td>
                      <td className="px-3 py-2 text-center font-mono text-slate-600">
                        {st.before_count.toLocaleString()}
                      </td>
                      <td
                        className={`px-3 py-2 text-center font-mono font-extrabold ${
                          applied ? 'text-emerald-700' : 'text-amber-600'
                        }`}
                      >
                        {applied
                          ? st.after_count.toLocaleString()
                          : `${st.after_count.toLocaleString()} (خام: ${st.raw_candidate_count})`}
                      </td>
                      <td className="px-3 py-2 text-center font-bold">
                        {applied ? (
                          <span className="px-2 py-0.5 rounded bg-emerald-50 text-emerald-700 border border-emerald-200 text-[11px]">
                            {st.status_label}
                          </span>
                        ) : (
                          <span className="px-2 py-0.5 rounded bg-amber-50 text-amber-800 border border-amber-200 text-[11px]">
                            {st.status_label}
                          </span>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </CollapsibleBox>

      {/* Box 2: Clean Empirical Price Projections (P0 / TP1 / TP2 / TP3 / Adverse) Referenced to KXAMZNPERP */}
      {data?.kalshi_targets && (
        <CollapsibleBox
          storageKey="tab2_amzn_empirical_projections"
          defaultExpanded={false}
          title={
            <>
              مرجع تحلیلی دامنه قیمتی همزادهای اکسل آمازون (<span className="font-mono">P₀ / TP1..TP3</span> ←{' '}
              <span className="font-mono text-orange-700">KXAMZNPERP</span>)
            </>
          }
          icon={<Scale className="h-3.5 w-3.5 text-orange-600" />}
          summaryPills={
            <>
              <span dir="ltr" className="rounded bg-slate-900 text-orange-300 px-2 py-0.5 font-mono font-extrabold">
                P₀ ${formatPrice(effectiveP0)}
              </span>
              {data.kalshi_targets.tp1 && (
                <span dir="ltr" className="rounded bg-teal-50 border border-teal-300 text-teal-950 px-2 py-0.5 font-mono font-bold">
                  TP1 ${formatPrice(data.kalshi_targets.tp1.price)}
                </span>
              )}
              {data.kalshi_targets.tp2 && (
                <span dir="ltr" className="rounded bg-emerald-50 border border-emerald-300 text-emerald-950 px-2 py-0.5 font-mono font-bold">
                  TP2 ${formatPrice(data.kalshi_targets.tp2.price)}
                </span>
              )}
              <span className="rounded bg-orange-50 border border-orange-300 text-orange-950 px-2 py-0.5 font-bold">
                اجرای معاملات منحصراً در پنل KXAMZNPERP بالا (بدون استاپ‌لاس · ۰.۰۲ سهم)
              </span>
            </>
          }
          bodyClassName="p-3.5 border-t border-slate-200 space-y-3"
        >
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-bold text-slate-700">قیمت پایه مرجع سهم (P₀ $):</span>
              <input
                type="number"
                step="0.01"
                dir="ltr"
                value={customBasePrice ?? ''}
                placeholder={data.kalshi_targets.base_price.toFixed(2)}
                onChange={(e) => {
                  if (!onChangeCustomBasePrice) return;
                  const v = e.target.value.trim();
                  onChangeCustomBasePrice(v === '' ? null : Number(v));
                }}
                className="h-7 w-28 rounded border border-slate-300 px-2 font-mono text-xs font-extrabold text-slate-900"
              />
              {customBasePrice !== null && onChangeCustomBasePrice && (
                <button
                  type="button"
                  onClick={() => onChangeCustomBasePrice(null)}
                  className="h-7 px-2 rounded border border-slate-300 bg-slate-50 hover:bg-slate-100 text-[11px] font-bold text-slate-700"
                >
                  بازگشت به P₀ پیش‌فرض
                </button>
              )}
            </div>
            {onChangeScalingMode && (
              <div className="inline-flex rounded-lg border border-slate-300 bg-slate-100 p-0.5 text-[11px]">
                <button
                  type="button"
                  onClick={() => onChangeScalingMode('pct')}
                  className={`px-2.5 py-0.5 rounded font-bold ${
                    scalingMode === 'pct' ? 'bg-slate-900 text-orange-300' : 'text-slate-600'
                  }`}
                >
                  مقیاس درصدی (%)
                </button>
                <button
                  type="button"
                  onClick={() => onChangeScalingMode('dollar')}
                  className={`px-2.5 py-0.5 rounded font-bold ${
                    scalingMode === 'dollar' ? 'bg-slate-900 text-orange-300' : 'text-slate-600'
                  }`}
                >
                  مقیاس دلاری ($)
                </button>
              </div>
            )}
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-2.5 text-xs">
            <div className="rounded-xl border border-teal-200 bg-teal-50/50 p-3">
              <div className="font-extrabold text-teal-950">TP1 · چارک اول هم‌جهت (P25)</div>
              <div dir="ltr" className="font-mono text-base font-black text-slate-950 mt-1">
                {data.kalshi_targets.tp1 ? `$${formatPrice(data.kalshi_targets.tp1.price)}` : '—'}
              </div>
              {data.kalshi_targets.tp1 && (
                <div dir="ltr" className="font-mono text-[11px] text-teal-800">
                  {data.kalshi_targets.tp1.delta >= 0 ? '+' : ''}
                  {data.kalshi_targets.tp1.delta.toFixed(2)}$ ({data.kalshi_targets.tp1.pct >= 0 ? '+' : ''}
                  {data.kalshi_targets.tp1.pct.toFixed(2)}%)
                </div>
              )}
            </div>

            <div className="rounded-xl border border-emerald-200 bg-emerald-50/50 p-3">
              <div className="font-extrabold text-emerald-950">TP2 · میانه هم‌جهت (P50)</div>
              <div dir="ltr" className="font-mono text-base font-black text-slate-950 mt-1">
                {data.kalshi_targets.tp2 ? `$${formatPrice(data.kalshi_targets.tp2.price)}` : '—'}
              </div>
              {data.kalshi_targets.tp2 && (
                <div dir="ltr" className="font-mono text-[11px] text-emerald-800">
                  {data.kalshi_targets.tp2.delta >= 0 ? '+' : ''}
                  {data.kalshi_targets.tp2.delta.toFixed(2)}$ ({data.kalshi_targets.tp2.pct >= 0 ? '+' : ''}
                  {data.kalshi_targets.tp2.pct.toFixed(2)}%)
                </div>
              )}
            </div>

            <div className="rounded-xl border border-amber-200 bg-amber-50/50 p-3">
              <div className="font-extrabold text-amber-950">TP3 · چارک سوم هم‌جهت (P75)</div>
              <div dir="ltr" className="font-mono text-base font-black text-slate-950 mt-1">
                {data.kalshi_targets.tp3 ? `$${formatPrice(data.kalshi_targets.tp3.price)}` : '—'}
              </div>
              {data.kalshi_targets.tp3 && (
                <div dir="ltr" className="font-mono text-[11px] text-amber-800">
                  {data.kalshi_targets.tp3.delta >= 0 ? '+' : ''}
                  {data.kalshi_targets.tp3.delta.toFixed(2)}$ ({data.kalshi_targets.tp3.pct >= 0 ? '+' : ''}
                  {data.kalshi_targets.tp3.pct.toFixed(2)}%)
                </div>
              )}
            </div>

            <div className="rounded-xl border border-rose-200 bg-rose-50/50 p-3">
              <div className="font-extrabold text-rose-950">نوسان خلاف‌جهت تاریخی (Adverse P75)</div>
              <div dir="ltr" className="font-mono text-base font-black text-slate-950 mt-1">
                {data.kalshi_targets.adverse_bound
                  ? `$${formatPrice(data.kalshi_targets.adverse_bound.price)}`
                  : '—'}
              </div>
              <div className="text-[10px] text-rose-800 mt-0.5 font-bold">
                فقط مرجع آماری (استاپ‌لاس KXAMZNPERP مطلقاً صفر است)
              </div>
            </div>
          </div>
        </CollapsibleBox>
      )}

      {/* Box 3: Collapsible Exact Surviving Excel Rows (with Overlap 1..5 & Projected_Close columns) */}
      <CollapsibleBox
        storageKey="tab2_final_twins"
        title={
          <>
            ۲.{' '}
            {isEnsemble
              ? isWeekly
                ? 'استخر یکتای هفته‌های همزاد نهایی (بدون تکرار تاریخ)'
                : 'استخر یکتای همزادهای نهایی اکسل (بدون تکرار تاریخ)'
              : isWeekly
              ? 'هفته‌های نهایی فیلترشده از دیتابیس اکسل'
              : 'ردیف‌های نهایی فیلترشده از دیتابیس اکسل'}{' '}
            (<span className="font-mono">{data?.final_count ?? 0}</span>{' '}
            {isWeekly ? 'هفته همزاد جمع خام' : 'ردیف مشابه واقعی'})
          </>
        }
        icon={<Layers className="h-3.5 w-3.5 text-emerald-700" />}
        summaryPills={twinsSummaryPills}
        headerRight={
          <span className="text-[11px] text-slate-500">
            کلیک روی تاریخ هر ردیف = انتخاب به عنوان {isWeekly ? 'هفته هدف ★' : 'روز هدف ★'}
          </span>
        }
        bodyClassName="p-0 border-t border-slate-200"
      >
        <div className="overflow-x-auto">
          <table className="w-full text-xs text-right" dir="rtl">
            <thead className="bg-slate-100 border-b border-slate-200 text-slate-600 font-mono text-[10px] font-bold uppercase">
              <tr>
                <th className="px-2.5 py-2 text-center w-12">#</th>
                <th className="px-2.5 py-2 text-right">{isWeekly ? 'WEEK END' : 'DATE'}</th>
                {isEnsemble && (
                  <th className="px-2.5 py-2 text-center bg-indigo-50 text-indigo-950">
                    OVERLAP (اشتراک)
                  </th>
                )}
                <th className="px-2.5 py-2 text-right">{isWeekly ? 'TYPE' : 'DAY'}</th>
                <th className="px-2.5 py-2 text-right">PRICE</th>
                <th className="px-2.5 py-2 text-right">Δ USD</th>
                <th className="px-2.5 py-2 text-right">RET %</th>
                <th className="px-2.5 py-2 text-right bg-amber-50 text-amber-950">
                  PROJ CLOSE (17:00)
                </th>
                <th className="px-2.5 py-2 text-center">RESULT</th>
                <th className="px-2 py-2 text-center">PRIM-1</th>
                <th className="px-2 py-2 text-center">PRIM-2</th>
                <th className="px-2 py-2 text-center">PRIM-3</th>
                <th className="px-2 py-2 text-center">PRIM-4</th>
                <th className="px-2 py-2 text-center">FINAL-1</th>
                <th className="px-2 py-2 text-center">FINAL-2</th>
                <th className="px-2 py-2 text-center">FINAL-3</th>
                <th className="px-2 py-2 text-center">FINAL-4</th>
                <th className="px-2.5 py-2 text-center">GEO-FIG</th>
                <th className="px-2.5 py-2 text-center">BCD</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {(data?.final_rows || []).map((row) => {
                const projClose =
                  effectiveP0 > 0
                    ? scalingMode === 'dollar'
                      ? row.price_change !== null
                        ? effectiveP0 + row.price_change
                        : null
                      : row.return_pct !== null
                      ? effectiveP0 * (1.0 + row.return_pct / 100.0)
                      : null
                    : row.projected_close ?? null;

                const ovCount = row.overlap_count ?? 1;
                const incTotal = ensMeta?.included_members_count ?? ensMeta?.total_members ?? 1;

                return (
                  <tr key={row.row_order} className="hover:bg-sky-50/40">
                    <td className="px-2.5 py-2 text-center text-slate-400 font-mono">{row.row_order}</td>
                    <td className="px-2.5 py-2 font-mono font-bold text-slate-800 whitespace-nowrap">
                      <button
                        type="button"
                        onClick={() => onChangeTargetDate(row.date)}
                        className="hover:text-sky-700 hover:underline"
                      >
                        {row.date}
                      </button>
                    </td>
                    {isEnsemble && (
                      <td className="px-2.5 py-2 text-center bg-indigo-50/40 whitespace-nowrap">
                        <span
                          data-testid="twin-overlap-badge"
                          title={(row.matched_members || []).join(' + ')}
                          className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full border font-mono text-[10px] font-extrabold ${
                            ovCount >= 3
                              ? 'bg-emerald-100 border-emerald-400 text-emerald-950'
                              : ovCount === 2
                              ? 'bg-indigo-100 border-indigo-300 text-indigo-950'
                              : 'bg-white border-slate-300 text-slate-700'
                          }`}
                        >
                          <span>
                            Overlap {ovCount}/{incTotal}
                          </span>
                        </span>
                      </td>
                    )}
                    <td className="px-2.5 py-2 font-mono text-[11px] text-slate-500 whitespace-nowrap">
                      {row.day}
                      {isWeekly && (row.days_badge || row.cells?.Is_Same_Weekday) ? (
                        <span className="ml-1 px-1 py-0.2 rounded bg-indigo-50 border border-indigo-200 text-indigo-800 text-[10px] font-extrabold">
                          {row.days_badge || row.cells?.Is_Same_Weekday}
                        </span>
                      ) : null}
                    </td>
                    <td className="px-2.5 py-2 font-mono text-slate-700 whitespace-nowrap">
                      {formatPrice(row.price)}
                    </td>
                    <td
                      dir="ltr"
                      className={`px-2.5 py-2 font-mono font-bold whitespace-nowrap ${
                        (row.price_change || 0) >= 0 ? 'text-emerald-700' : 'text-rose-600'
                      }`}
                    >
                      {row.price_change !== null
                        ? `${row.price_change >= 0 ? '+' : ''}${row.price_change.toFixed(2)}`
                        : '—'}
                    </td>
                    <td
                      dir="ltr"
                      className={`px-2.5 py-2 font-mono font-semibold whitespace-nowrap ${
                        (row.return_pct || 0) >= 0 ? 'text-emerald-700' : 'text-rose-600'
                      }`}
                    >
                      {row.return_pct !== null
                        ? `${row.return_pct >= 0 ? '+' : ''}${row.return_pct.toFixed(2)}%`
                        : '—'}
                    </td>
                    <td
                      dir="ltr"
                      data-testid="twin-projected-close"
                      className="px-2.5 py-2 font-mono font-extrabold text-amber-950 bg-amber-50/55 whitespace-nowrap"
                    >
                      {projClose !== null ? `$${formatPrice(projClose)}` : '—'}
                    </td>
                    <td className="px-2.5 py-2 text-center">
                      <ResultBadge dir={row.actual_dir} />
                    </td>
                    {row.prim.map((v, idx) => (
                      <td key={`ap-${idx}`} className="px-2 py-2 text-center">
                        <ElementCell value={v} />
                      </td>
                    ))}
                    {row.final.map((v, idx) => (
                      <td key={`af-${idx}`} className="px-2 py-2 text-center">
                        <ElementCell value={v} />
                      </td>
                    ))}
                    <td className="px-2.5 py-2 text-center font-mono font-bold tracking-widest text-violet-700">
                      {row.geo_fig || '—'}
                    </td>
                    <td dir="ltr" className="px-2.5 py-2 text-center font-mono font-bold text-sky-800">
                      {row.cells?.BCD_Phase || '—'}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </CollapsibleBox>
    </div>
  );
};
