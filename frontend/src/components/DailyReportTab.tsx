import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity,
  Bot,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Clock,
  Download,
  ExternalLink,
  FileSpreadsheet,
  Play,
  RefreshCw,
  Save,
  ShieldAlert,
  ShieldCheck,
  Target,
  TrendingDown,
  TrendingUp,
  Zap,
} from 'lucide-react';
import { api } from '../api';
import {
  AutoPilotConfig,
  AutoPilotExecutionMode,
  AutoPilotStatusResponse,
  DailyPositionReport,
  DailyReportLeg,
  DailyReportsKpiSummary,
  PERP_AUTOPILOT_BADGE_FA,
  PerpBlockMode,
  PerpZigzagMode,
  PriorityChain,
  TimeframeMode,
} from '../types';
import { CollapsibleBox } from './CollapsibleBox';
import { formatPrice } from './TableBadges';

interface Props {
  dailyChains: PriorityChain[];
  weeklyChains: PriorityChain[];
  onAutoPilotStateChange?: (summary: {
    enabled: boolean;
    executionMode: AutoPilotExecutionMode;
    openPositionsCount: number;
  }) => void;
  onJumpToTargetDate?: (timeframe: TimeframeMode, targetDate: string) => void;
  onNotify?: (msg: string, isError?: boolean) => void;
}

const DEFAULT_KPI: DailyReportsKpiSummary = {
  total_reports: 0,
  executed_positions_count: 0,
  open_count: 0,
  waiting_count: 0,
  tp_hit_count: 0,
  settled_count: 0,
  settled_win_count: 0,
  settled_loss_count: 0,
  skipped_count: 0,
  closed_count: 0,
  win_count: 0,
  loss_count: 0,
  win_rate_pct: 0,
  total_fees_usd: 0,
  total_invested_usd: 0,
  open_exposure_usd: 0,
  unrealized_pnl_usd: 0,
  realized_pnl_usd: 0,
  net_total_pnl_usd: 0,
};

function toPersianDigits(val: string | number): string {
  return String(val).replace(/\d/g, (d) => '۰۱۲۳۴۵۶۷۸۹'[Number(d)]);
}

function formatSignedUsd(val: number | null | undefined): string {
  if (val === null || val === undefined || Number.isNaN(val)) return '—';
  const sign = val > 0 ? '+' : val < 0 ? '-' : '';
  return `${sign}$${Math.abs(val).toFixed(2)}`;
}

function formatSignedPct(val: number | null | undefined): string {
  if (val === null || val === undefined || Number.isNaN(val)) return '—';
  const sign = val > 0 ? '+' : '';
  return `${sign}${val.toFixed(2)}%`;
}

function resolveLegPullbackBadge(lg: DailyReportLeg): { text: string; cls: string } | null {
  const isPullbackRole =
    lg.role === 'pullback_limit' || Boolean(lg.cancel_after_et);
  if (!isPullbackRole && !lg.order_status_label) {
    return null;
  }
  const ordSt = String(lg.order_status || lg.leg_status || '').toUpperCase();
  const expEt = lg.cancel_after_et || '11:30';
  if (ordSt === 'RESTING' || lg.leg_status === 'RESTING') {
    return {
      text: lg.order_status_label || `RESTING @ ${lg.entry_price_cents}¢ تا ${expEt} ET`,
      cls: 'bg-amber-100 text-amber-950 border-amber-400',
    };
  }
  if (ordSt === 'CANCELED' || lg.leg_status === 'CANCELED') {
    return {
      text: lg.order_status_label || 'CANCELED 11:30',
      cls: 'bg-slate-200 text-slate-700 border-slate-300',
    };
  }
  if (ordSt === 'PARTIAL_CANCELED_1130') {
    const filledCnt = lg.filled_contracts ?? lg.contracts;
    return {
      text: lg.order_status_label || `FILLED در پولبک (${filledCnt}×) · CANCELED 11:30`,
      cls: 'bg-emerald-100 text-emerald-950 border-emerald-400',
    };
  }
  if (isPullbackRole) {
    return {
      text: lg.order_status_label || 'FILLED در پولبک',
      cls: 'bg-emerald-100 text-emerald-950 border-emerald-400',
    };
  }
  return null;
}

function resolveLegStrategy4Meta(lg: DailyReportLeg): {
  evPct: number;
  tpContracts: number;
  runnerContracts: number;
  isFreeRoll: boolean;
  pullbackBadge: { text: string; cls: string } | null;
} {
  let evPct = 0;
  if (typeof lg.ev_per_dollar_pct === 'number' && Number.isFinite(lg.ev_per_dollar_pct)) {
    evPct = lg.ev_per_dollar_pct;
  } else if (typeof lg.ev_per_dollar === 'number' && Number.isFinite(lg.ev_per_dollar)) {
    evPct = lg.ev_per_dollar * 100;
  } else {
    const contracts = Math.max(1, Number(lg.contracts) || 1);
    const cEff =
      (Number(lg.entry_price_cents) || 0) / 100 +
      (Number(lg.fee_dollars) || 0) / contracts;
    const qModel = (Number(lg.fair_cents) || 0) / 100;
    evPct = cEff > 0 ? ((qModel - cEff) / cEff) * 100 : 0;
  }

  const isRestingOrCanceled =
    lg.leg_status === 'RESTING' ||
    lg.leg_status === 'CANCELED' ||
    String(lg.order_status || '').toUpperCase() === 'RESTING' ||
    String(lg.order_status || '').toUpperCase() === 'CANCELED';
  const totalContracts = isRestingOrCanceled
    ? Math.max(0, Number(lg.filled_contracts ?? 0))
    : Math.max(0, Number(lg.contracts) || 0);
  const tpContracts =
    typeof lg.tp_sell_contracts === 'number' && Number.isFinite(lg.tp_sell_contracts)
      ? Math.max(0, Math.min(totalContracts, lg.tp_sell_contracts))
      : lg.auto_tp_cents
      ? totalContracts
      : 0;
  const runnerContracts = isRestingOrCanceled
    ? totalContracts
    : typeof lg.runner_contracts === 'number' && Number.isFinite(lg.runner_contracts)
    ? Math.max(0, lg.runner_contracts)
    : Math.max(0, totalContracts - tpContracts);
  const isFreeRoll =
    (lg.freeroll_sell_count ?? 0) > 0 ||
    lg.exit_strategy === 'FREEROLL_PARTIAL_PLUS_RUNNER' ||
    lg.exit_strategy === 'FREEROLL_FULL_LEG1' ||
    (lg.role === 'safe_anchor' && tpContracts > 0) ||
    (tpContracts > 0 && runnerContracts > 0);

  return {
    evPct,
    tpContracts,
    runnerContracts,
    isFreeRoll,
    pullbackBadge: resolveLegPullbackBadge(lg),
  };
}

function formatLiveNyClock(offsetMs: number): string {
  const dt = new Date(Date.now() + offsetMs);
  try {
    const fmt = new Intl.DateTimeFormat('en-CA', {
      timeZone: 'America/New_York',
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      hour12: false,
      timeZoneName: 'short',
    });
    return fmt.format(dt).replace(',', '');
  } catch {
    return dt.toISOString();
  }
}

function statusBadgeStyle(status: string): string {
  switch (status) {
    case 'OPEN':
      return 'bg-sky-100 text-sky-950 border-sky-300';
    case 'FREEROLL_RUNNER':
      return 'bg-indigo-100 text-indigo-950 border-indigo-300';
    case 'TP_HIT':
      return 'bg-emerald-100 text-emerald-950 border-emerald-400';
    case 'SETTLED_WIN':
      return 'bg-emerald-600 text-white border-emerald-700';
    case 'SETTLED_LOSS':
      return 'bg-rose-100 text-rose-900 border-rose-300';
    case 'WAITING_PULLBACK_ANTI_CHASE':
      return 'bg-rose-100 text-rose-950 border-rose-400';
    case 'WAITING_FOR_WINDOW':
    case 'WAITING_FOR_EDGE':
    case 'MARKET_DATA_UNAVAILABLE':
      return 'bg-amber-100 text-amber-950 border-amber-300';
    case 'SKIPPED_ANTI_CHASE':
    case 'T2_SKIPPED_ANTI_CHASE':
      return 'bg-rose-50 text-rose-900 border-rose-300';
    case 'SKIPPED_LOW_CONSENSUS':
    case 'SKIPPED_NO_EDGE':
      return 'bg-slate-100 text-slate-700 border-slate-300';
    default:
      return 'bg-slate-100 text-slate-700 border-slate-300';
  }
}

export const DailyReportTab: React.FC<Props> = ({
  dailyChains,
  weeklyChains,
  onAutoPilotStateChange,
  onJumpToTargetDate,
  onNotify,
}) => {
  const [statusData, setStatusData] = useState<AutoPilotStatusResponse | null>(null);
  const [configDraft, setConfigDraft] = useState<AutoPilotConfig>({
    enabled: false,
    execution_mode: 'DRY_RUN',
    daily_enabled: true,
    weekly_enabled: true,
    daily_chain_id: 'ens_ref3_aligned',
    weekly_chain_id: 'weekly_ens_ref3_aligned',
    entry_window_start_et: '20:00',
    entry_window_cutoff_et: '15:45',
    poll_interval_sec: 60,
    min_consensus_level: 'CAUTIOUS',
    min_net_edge_cents: 2.0,
    max_budget_usd: 50.0,
    weekly_max_budget_usd: 100.0,
    consensus_sizing_enabled: true,
    auto_tp_enabled: false,
    auto_sync_sheets: false,
    anchor_two_tranche_enabled: true,
    tranche1_weight: 0.6,
    anti_chase_max_atr: 0.6,
    gift_boost_atr: 0.25,
    perp_enabled: true,
    perp_block_mode: 'TWO_WAY_FLIP',
    perp_zigzag_mode: 'WEEKLY_TREND_OPEN',
    perp_base_budget_usd: 100.0,
  });
  const draftLoadedRef = useRef<boolean>(false);

  // Live NY clock offset vs browser clock
  const [serverClockOffsetMs, setServerClockOffsetMs] = useState<number>(0);
  const [liveNyClock, setLiveNyClock] = useState<string>(() => formatLiveNyClock(0));

  // Reports & Filters
  const [filterTimeframe, setFilterTimeframe] = useState<string>('all');
  const [filterMode, setFilterMode] = useState<string>('all');
  const [filterStatus, setFilterStatus] = useState<string>('all');
  const [filterSource, setFilterSource] = useState<string>('all');

  const [reports, setReports] = useState<DailyPositionReport[]>([]);
  const [kpi, setKpi] = useState<DailyReportsKpiSummary>(DEFAULT_KPI);
  const [expandedReportId, setExpandedReportId] = useState<string | null>(null);

  const [isSavingConfig, setIsSavingConfig] = useState<boolean>(false);
  const [isRunningNow, setIsRunningNow] = useState<boolean>(false);
  const [isReconciling, setIsReconciling] = useState<boolean>(false);
  const [isExporting, setIsExporting] = useState<boolean>(false);
  const [isLoadingReports, setIsLoadingReports] = useState<boolean>(false);
  const [deletingReportId, setDeletingReportId] = useState<string | null>(null);

  const notify = useCallback(
    (msg: string, isError = false) => {
      if (onNotify) onNotify(msg, isError);
    },
    [onNotify]
  );

  const syncParentBadge = useCallback(
    (st: AutoPilotStatusResponse) => {
      if (onAutoPilotStateChange) {
        onAutoPilotStateChange({
          enabled: st.config.enabled,
          executionMode: st.config.execution_mode,
          openPositionsCount: st.open_positions_count,
        });
      }
    },
    [onAutoPilotStateChange]
  );

  const fetchStatus = useCallback(
    async (overwriteForm = false) => {
      try {
        const st = await api.getAutoPilotStatus();
        setStatusData(st);
        syncParentBadge(st);
        if (st.now_utc) {
          const srvMs = Date.parse(st.now_utc);
          if (Number.isFinite(srvMs)) {
            setServerClockOffsetMs(srvMs - Date.now());
          }
        }
        if (!draftLoadedRef.current || overwriteForm) {
          setConfigDraft(st.config);
          draftLoadedRef.current = true;
        }
      } catch (err: unknown) {
        notify(err instanceof Error ? err.message : 'خطا در دریافت وضعیت اتوپایلوت', true);
      }
    },
    [notify, syncParentBadge]
  );

  const fetchReports = useCallback(async () => {
    setIsLoadingReports(true);
    try {
      const res = await api.getDailyReports({
        timeframe: filterTimeframe,
        mode: filterMode,
        status: filterStatus,
        source: filterSource,
        limit: 250,
      });
      setReports(res.reports);
      setKpi(res.kpi_summary);
    } catch (err: unknown) {
      notify(err instanceof Error ? err.message : 'خطا در دریافت لیست گزارش روزانه', true);
    } finally {
      setIsLoadingReports(false);
    }
  }, [filterTimeframe, filterMode, filterStatus, filterSource, notify]);

  useEffect(() => {
    fetchStatus(true);
  }, [fetchStatus]);

  useEffect(() => {
    fetchReports();
  }, [fetchReports]);

  // 1-second live NY ET clock + 20-second background status/reports refresh
  useEffect(() => {
    const clockTimer = window.setInterval(() => {
      setLiveNyClock(formatLiveNyClock(serverClockOffsetMs));
    }, 1000);
    const pollTimer = window.setInterval(() => {
      fetchStatus(false);
      fetchReports();
    }, 20000);
    return () => {
      window.clearInterval(clockTimer);
      window.clearInterval(pollTimer);
    };
  }, [serverClockOffsetMs, fetchStatus, fetchReports]);

  const handleSaveConfig = async (overridePatch?: Partial<AutoPilotConfig>) => {
    const nextCfg: AutoPilotConfig = { ...configDraft, ...(overridePatch || {}) };
    setIsSavingConfig(true);
    try {
      const res = await api.saveAutoPilotConfig(nextCfg);
      setConfigDraft(res.config);
      setStatusData(res.status);
      syncParentBadge(res.status);
      notify(res.message);
    } catch (err: unknown) {
      notify(err instanceof Error ? err.message : 'خطا در ذخیره تنظیمات اتوپایلوت', true);
    } finally {
      setIsSavingConfig(false);
    }
  };

  const handleRunNow = async () => {
    setIsRunningNow(true);
    try {
      const res = await api.runAutoPilotNow({
        ignore_time_window: true,
        reset_day_lock: false,
      });
      setStatusData(res.status);
      syncParentBadge(res.status);
      await fetchReports();

      const tfOutcomes = (res.cycle?.timeframes || {}) as Record<
        string,
        { action?: string; message?: string; report_id?: string }
      >;
      const firstOutcome = tfOutcomes.perp || tfOutcomes.daily || tfOutcomes.weekly;
      if (firstOutcome?.report_id) {
        setExpandedReportId(firstOutcome.report_id);
      }
      notify(
        firstOutcome?.message ||
          (res.cycle?.reason as string) ||
          'چرخه تطبیق فوری KXAMZNPERP با موفقیت اجرا شد.'
      );
    } catch (err: unknown) {
      notify(err instanceof Error ? err.message : 'خطا در اجرای فوری اتوپایلوت', true);
    } finally {
      setIsRunningNow(false);
    }
  };

  const handleReconcile = async () => {
    setIsReconciling(true);
    try {
      const res = await api.reconcileDailyReports();
      await fetchReports();
      await fetchStatus(false);
      notify(res.message);
    } catch (err: unknown) {
      notify(err instanceof Error ? err.message : 'خطا در همگام‌سازی پوزیشن‌ها', true);
    } finally {
      setIsReconciling(false);
    }
  };

  const handleDownloadXlsx = async () => {
    setIsExporting(true);
    try {
      await api.downloadDailyReportsXlsx({
        timeframe: filterTimeframe,
        mode: filterMode,
        status: filterStatus,
        source: filterSource,
      });
      notify('فایل اکسل گزارش روزانه پوزیشن‌ها دانلود شد.');
    } catch (err: unknown) {
      notify(err instanceof Error ? err.message : 'خطا در دانلود اکسل گزارش روزانه', true);
    } finally {
      setIsExporting(false);
    }
  };

  const handleDeleteReport = async (rep: DailyPositionReport) => {
    setDeletingReportId(rep.report_id);
    try {
      const res = await api.deleteDailyReport(rep.report_id);
      if (expandedReportId === rep.report_id) {
        setExpandedReportId(null);
      }
      if (res.status) {
        setStatusData(res.status);
        syncParentBadge(res.status);
      } else {
        await fetchStatus(false);
      }
      await fetchReports();
      notify(res.message);
    } catch (err: unknown) {
      notify(err instanceof Error ? err.message : 'خطا در بازنشانی قفل و حذف رکورد', true);
    } finally {
      setDeletingReportId(null);
    }
  };

  const renderChainOptions = useCallback((chainsList: PriorityChain[], isWeekly: boolean) => {
    const ensembles = chainsList.filter((c) => c.is_ensemble);
    const nonEnsembles = chainsList.filter((c) => !c.is_ensemble && !c.is_empty);
    return (
      <>
        <option value="auto_top1_ensemble">
          ★ برترین فرمول توافقی {isWeekly ? 'هفته' : 'روز'} از تب ۴ (رتبه #1 خودکار)
        </option>
        {ensembles.length > 0 && (
          <optgroup label="🤝 فرمول‌های توافقی چندپایه قفل‌شده (۶ فرمول)">
            {ensembles.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name}
              </option>
            ))}
          </optgroup>
        )}
        {nonEnsembles.length > 0 && (
          <optgroup label="📌 فرمول‌های پایه قفل‌شده و اسلات‌های کشف">
            {nonEnsembles.map((c) => (
              <option key={c.id} value={c.id}>
                {c.locked_builtin && !c.name.startsWith('🔒') ? `🔒 ${c.name}` : c.name}
              </option>
            ))}
          </optgroup>
        )}
      </>
    );
  }, []);

  const botActiveState = useMemo(() => {
    const cfg = statusData?.config || configDraft;
    if (!cfg.enabled) {
      return {
        label: 'خاموش (غیرفعال)',
        cls: 'bg-slate-200 text-slate-800 border-slate-300',
        dotCls: 'bg-slate-500',
      };
    }
    if (cfg.execution_mode === 'LIVE') {
      return {
        label: 'فعال LIVE (ارسال واقعی به کالشی)',
        cls: 'bg-rose-100 text-rose-950 border-rose-400',
        dotCls: 'bg-rose-600 animate-pulse',
      };
    }
    return {
      label: 'فعال DRY-RUN (معامله کاغذی خودکار)',
      cls: 'bg-emerald-100 text-emerald-950 border-emerald-400',
      dotCls: 'bg-emerald-600 animate-pulse',
    };
  }, [statusData?.config, configDraft]);

  const cycleBadgeCls = useMemo(() => {
    const st = statusData?.today_cycle_state;
    if (st === 'POSITION_ENTERED') return 'bg-emerald-100 text-emerald-950 border-emerald-400';
    if (st === 'TRANCHE_1_OPEN') return 'bg-sky-100 text-sky-950 border-sky-400';
    if (st === 'WAITING_PULLBACK_ANTI_CHASE') return 'bg-rose-100 text-rose-950 border-rose-400';
    if (st === 'WAITING_FOR_EDGE' || st === 'SCANNING_WINDOW')
      return 'bg-amber-100 text-amber-950 border-amber-400';
    if (st === 'SKIPPED_BY_GATE') return 'bg-rose-100 text-rose-900 border-rose-300';
    return 'bg-slate-100 text-slate-800 border-slate-300';
  }, [statusData?.today_cycle_state]);

  return (
    <div data-testid="daily-report-tab" className="space-y-3.5">
      {/* =====================================================================
          BOX 1: AUTOPILOT COMMAND & SCHEDULER CENTER
         ===================================================================== */}
      <CollapsibleBox
        storageKey="daily_report_autopilot_cmd"
        testId="autopilot-command-box"
        defaultExpanded={true}
        className="rounded-xl border-2 border-amber-300 bg-white shadow-xs overflow-hidden"
        headerClassName="px-3.5 py-2.5 bg-gradient-to-l from-amber-50/90 via-slate-50 to-emerald-50/50 hover:bg-amber-100/50 transition-colors"
        bodyClassName="p-3.5 border-t border-amber-200 space-y-3.5"
        icon={<Bot className="h-4 w-4 text-amber-700" />}
        title="🤖 مرکز فرماندهی و زمان‌بندی ربات اتوپایلوت KXAMZNPERP (پلی‌بوک ۳۲ پترن هفتگی)"
        summaryPills={
          <>
            <span
              data-testid="autopilot-strategy4-badge"
              className="inline-flex items-center gap-1 rounded-md border border-indigo-300 bg-indigo-50 text-indigo-950 px-2 py-0.5 text-[10px] font-extrabold"
            >
              {statusData?.strategy_badge_fa || PERP_AUTOPILOT_BADGE_FA}
            </span>
            <span
              data-testid="autopilot-status-pill"
              className={`inline-flex items-center gap-1.5 rounded-md border px-2 py-0.5 text-[11px] font-extrabold ${botActiveState.cls}`}
            >
              <span className={`h-2 w-2 rounded-full ${botActiveState.dotCls}`} />
              <span>{botActiveState.label}</span>
            </span>
            <span className="inline-flex items-center gap-1 rounded-md bg-slate-900 text-amber-300 px-2 py-0.5 font-mono text-[11px] font-bold ltr-num">
              <Clock className="h-3 w-3" />
              <span>NY: {statusData?.now_et || liveNyClock}</span>
            </span>
            {statusData?.today_cycle_label_fa && (
              <span
                className={`rounded-md border px-2 py-0.5 text-[10px] font-extrabold ${cycleBadgeCls}`}
              >
                {statusData.today_cycle_label_fa}
              </span>
            )}
          </>
        }
        headerRight={
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={handleRunNow}
              disabled={isRunningNow}
              data-testid="autopilot-run-now-header-btn"
              className="h-7 px-2.5 rounded-lg bg-slate-900 hover:bg-slate-800 text-amber-300 text-[11px] font-extrabold inline-flex items-center gap-1 shadow-2xs disabled:opacity-50"
            >
              <Zap className={`h-3.5 w-3.5 ${isRunningNow ? 'animate-pulse' : ''}`} />
              <span>{isRunningNow ? 'در حال بررسی...' : '⚡ اجرای فوری بررسی الان'}</span>
            </button>
          </div>
        }
      >
        {/* Top Live Telemetry Strip */}
        <div
          data-testid="autopilot-telemetry-strip"
          className="rounded-xl border border-slate-200 bg-slate-900 text-slate-100 p-3 grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-2.5 text-xs"
        >
          <div className="rounded-lg bg-slate-800/90 border border-slate-700 px-3 py-2 flex flex-col gap-1">
            <span className="text-[10px] text-slate-400 font-bold">ساعت زنده سرور به وقت نیویورک (ET)</span>
            <div
              dir="ltr"
              data-testid="autopilot-ny-clock"
              className="font-mono text-sm font-extrabold text-amber-300 ltr-num"
            >
              {liveNyClock}
            </div>
          </div>

          <div className="rounded-lg bg-slate-800/90 border border-slate-700 px-3 py-2 flex flex-col gap-1">
            <span className="text-[10px] text-slate-400 font-bold">وضعیت فعلی ربات و قرارداد فعال</span>
            <div className="flex flex-wrap items-center gap-1.5">
              <span
                className={`inline-flex items-center gap-1.5 rounded px-2 py-0.5 text-[11px] font-extrabold border ${botActiveState.cls}`}
              >
                <span className={`h-2 w-2 rounded-full ${botActiveState.dotCls}`} />
                <span>{botActiveState.label}</span>
              </span>
              <span className="rounded bg-amber-500/20 border border-amber-400/50 px-1.5 py-0.5 font-mono text-[10px] font-extrabold text-amber-300 ltr-num">
                {statusData?.active_ticker || 'KXAMZNPERP'}
              </span>
            </div>
          </div>

          <div className="rounded-lg bg-slate-800/90 border border-slate-700 px-3 py-2 flex flex-col gap-1">
            <span className="text-[10px] text-slate-400 font-bold">آخرین تیک زمان‌بند / بررسی بعدی (ET)</span>
            <div dir="ltr" className="font-mono text-[11px] font-bold text-sky-300 ltr-num">
              {statusData?.last_check_et || 'هنوز تیکی ثبت نشده'}
            </div>
            <div
              dir="ltr"
              data-testid="autopilot-next-check-et"
              className="font-mono text-[10px] font-bold text-amber-200 ltr-num"
            >
              Next: {statusData?.next_check_et || statusData?.perp_telemetry?.next_check_et || '—'}
            </div>
          </div>

          <div className="rounded-lg bg-slate-800/90 border border-slate-700 px-3 py-2 flex flex-col gap-1">
            <span className="text-[10px] text-slate-400 font-bold">وضعیت چرخه فعال KXAMZNPERP</span>
            <div className="text-xs font-extrabold text-emerald-300">
              {statusData?.today_cycle_label_fa || 'آماده بررسی'}
            </div>
          </div>
        </div>

        {/* Unified KXAMZNPERP 32-Pattern Weekly Playbook & Delta Rebalance Live Telemetry Strip */}
        {(() => {
          const pt = statusData?.perp_telemetry;
          const cat = pt?.category || '—';
          const catBadgeCls =
            cat === 'TREND_HOLD'
              ? 'bg-emerald-100 text-emerald-950 border-emerald-400'
              : cat === 'BLOCK_INFLECTION'
              ? 'bg-indigo-100 text-indigo-950 border-indigo-400'
              : cat === 'ZIGZAG_WEEKLY_OPEN'
              ? 'bg-amber-100 text-amber-950 border-amber-400'
              : 'bg-slate-100 text-slate-800 border-slate-300';
          const tgtPos = pt?.target_position || 'FLAT';
          const tgtPosCls =
            tgtPos === 'LONG'
              ? 'bg-emerald-100 text-emerald-950 border-emerald-400'
              : tgtPos === 'SHORT'
              ? 'bg-rose-100 text-rose-950 border-rose-400'
              : 'bg-slate-100 text-slate-800 border-slate-300';
          const currContracts = typeof pt?.current_contracts === 'number' ? pt.current_contracts : 0;
          const tgtContracts = typeof pt?.target_contracts === 'number' ? pt.target_contracts : 0;
          const deltaContracts = typeof pt?.delta_contracts === 'number' ? pt.delta_contracts : 0;

          return (
            <div
              data-testid="autopilot-perp-telemetry-strip"
              className="rounded-xl border border-amber-300 bg-gradient-to-l from-amber-50/80 via-white to-slate-50/90 p-3 grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-2.5 text-xs"
            >
              {/* Card 1: Active Week Pattern Code & Category */}
              <div className="rounded-lg border border-amber-200 bg-white px-3 py-2 flex flex-col justify-between gap-1">
                <div className="flex items-center justify-between text-[10px] font-extrabold text-amber-950">
                  <span>🧭 پترن هفته فعال KXAMZNPERP</span>
                  <span className="font-mono text-slate-500 ltr-num">
                    {pt?.week_monday ? `${pt.week_monday} .. ${pt.week_friday || ''}` : '—'}
                  </span>
                </div>
                <div className="flex items-center justify-between gap-1.5">
                  <span
                    dir="ltr"
                    data-testid="perp-telemetry-pattern-code"
                    className="rounded bg-slate-900 text-amber-300 px-2 py-0.5 font-mono text-sm font-extrabold tracking-wider ltr-num"
                  >
                    {pt?.pattern_code || '—'}
                  </span>
                  <span
                    dir="ltr"
                    data-testid="perp-telemetry-category"
                    className={`rounded border px-1.5 py-0.5 font-mono text-[10px] font-extrabold ltr-num ${catBadgeCls}`}
                  >
                    {cat}
                  </span>
                </div>
                <div className="flex items-center justify-between text-[10px] text-slate-700 font-semibold truncate">
                  <span className="truncate">{pt?.category_label_fa || 'در انتظار ارزیابی هفته فعال'}</span>
                  {pt?.week_open_p0 ? (
                    <span dir="ltr" className="font-mono font-bold text-slate-900 ltr-num shrink-0">
                      P₀:${formatPrice(pt.week_open_p0)}
                    </span>
                  ) : null}
                </div>
              </div>

              {/* Card 2: Today's Target Direction & Leverage */}
              <div className="rounded-lg border border-indigo-200 bg-white px-3 py-2 flex flex-col justify-between gap-1">
                <div className="flex items-center justify-between text-[10px] font-extrabold text-indigo-950">
                  <span>🎯 جهت و اهرم هدف امروز</span>
                  <span dir="ltr" className="font-mono text-slate-600 ltr-num">
                    {pt?.active_date || statusData?.today_et_date || '—'}
                  </span>
                </div>
                <div className="flex items-center justify-between gap-1.5">
                  <span
                    data-testid="perp-telemetry-target-dir"
                    className={`rounded border px-2 py-0.5 text-xs font-extrabold ${tgtPosCls}`}
                  >
                    {pt?.target_position_fa || tgtPos}
                  </span>
                  <span
                    dir="ltr"
                    data-testid="perp-telemetry-target-leverage"
                    className="font-mono text-sm font-extrabold text-slate-950 ltr-num"
                  >
                    {(pt?.target_leverage ?? 0).toFixed(2)}x
                  </span>
                </div>
                <div className="flex items-center justify-between text-[10px] text-slate-600 font-semibold">
                  <span>سقف سخت ≤ ۲.۵x · بدون استاپ‌لاس</span>
                  {pt?.weekly_trend_dir && (
                    <span dir="ltr" className="font-mono font-bold text-indigo-900 ltr-num">
                      W:{pt.weekly_trend_dir} ({pt.weekly_vote_ratio_label || '—'})
                    </span>
                  )}
                </div>
              </div>

              {/* Card 3: Current Position vs 0.02-Share Target Contracts */}
              <div className="rounded-lg border border-emerald-200 bg-white px-3 py-2 flex flex-col justify-between gap-1">
                <div className="flex items-center justify-between text-[10px] font-extrabold text-emerald-950">
                  <span>⚖️ پوزیشن فعلی و قرارداد هدف (۰.۰۲ سهم)</span>
                  <span dir="ltr" className="font-mono text-[10px] font-bold text-slate-500 ltr-num">
                    {pt?.execution_mode || configDraft.execution_mode}
                  </span>
                </div>
                <div dir="ltr" className="flex items-baseline justify-between font-mono ltr-num">
                  <span
                    data-testid="perp-telemetry-contracts"
                    className="text-xs font-extrabold text-slate-950"
                  >
                    Curr: {currContracts >= 0 ? '+' : ''}
                    {currContracts.toFixed(2)} ➔ Tgt: {tgtContracts >= 0 ? '+' : ''}
                    {tgtContracts.toFixed(2)}
                  </span>
                  <span
                    className={`rounded px-1.5 py-0.2 text-[10px] font-extrabold ${
                      Math.abs(deltaContracts) < 0.01
                        ? 'bg-slate-100 text-slate-700'
                        : deltaContracts > 0
                        ? 'bg-emerald-100 text-emerald-900'
                        : 'bg-rose-100 text-rose-900'
                    }`}
                  >
                    Δ {deltaContracts >= 0 ? '+' : ''}
                    {deltaContracts.toFixed(2)}
                  </span>
                </div>
                <div dir="ltr" className="flex items-center justify-between font-mono text-[10px] text-slate-600 font-bold ltr-num">
                  <span>
                    AMZN: {pt?.share_price_usd ? `$${formatPrice(pt.share_price_usd)}` : '—'}
                  </span>
                  <span>
                    ۰.۰۲sh:{' '}
                    {pt?.contract_price_usd ? `$${pt.contract_price_usd.toFixed(4)}` : '—'}
                  </span>
                </div>
              </div>

              {/* Card 4: Last Scheduler Action & Session Window */}
              <div className="rounded-lg border border-sky-200 bg-white px-3 py-2 flex flex-col justify-between gap-1">
                <div className="flex items-center justify-between gap-1 text-[10px] font-extrabold text-sky-950">
                  <span>⏱️ آخرین اقدام زمان‌بند و پنجره سشن</span>
                  <span
                    dir="ltr"
                    data-testid="perp-telemetry-window-slot"
                    className={`rounded border px-1.5 py-0.2 font-mono text-[9px] font-extrabold ltr-num ${
                      pt?.market_open
                        ? 'bg-emerald-50 text-emerald-900 border-emerald-300'
                        : 'bg-slate-100 text-slate-700 border-slate-300'
                    }`}
                  >
                    {pt?.window_slot || 'STANDBY'}
                  </span>
                </div>
                <div
                  dir="ltr"
                  data-testid="perp-telemetry-last-action"
                  className="font-mono text-xs font-extrabold text-slate-950 ltr-num truncate"
                >
                  {pt?.last_scheduler_action || 'STANDBY'}
                </div>
                <div
                  className="text-[10px] text-slate-700 font-semibold truncate"
                  title={pt?.last_scheduler_message_fa || pt?.window_reason_fa || ''}
                >
                  {pt?.last_scheduler_message_fa ||
                    pt?.window_reason_fa ||
                    'سشن پرپ: یکشنبه ۱۸:۰۰ تا جمعه ۱۷:۰۰ ET'}
                </div>
              </div>
            </div>
          );
        })()}

        {/* Unified KXAMZNPERP Settings Form Grid (Synced 100% with Tab 2 Single Source of Truth) */}
        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-4 gap-3 text-xs">
          {/* Col 1: Master Switch + Mode + Isolated KXAMZNPERP Info */}
          <div className="rounded-xl border border-slate-200 bg-slate-50/80 p-3 space-y-2.5">
            <div className="flex items-center justify-between">
              <span className="font-extrabold text-slate-900">۱. روشن / خاموش و حالت اجرا</span>
              <button
                type="button"
                role="switch"
                aria-checked={configDraft.enabled}
                data-testid="autopilot-enabled-toggle"
                onClick={() =>
                  setConfigDraft((prev) => ({ ...prev, enabled: !prev.enabled }))
                }
                className={`relative inline-flex h-6 w-11 shrink-0 items-center rounded-full transition-colors ${
                  configDraft.enabled ? 'bg-emerald-600' : 'bg-slate-300'
                }`}
              >
                <span
                  className={`inline-block h-5 w-5 transform rounded-full bg-white shadow transition-transform ${
                    configDraft.enabled ? '-translate-x-5' : '-translate-x-0.5'
                  }`}
                />
              </button>
            </div>

            <div className="grid grid-cols-2 gap-1.5">
              <button
                type="button"
                data-testid="autopilot-mode-dryrun"
                onClick={() =>
                  setConfigDraft((prev) => ({ ...prev, execution_mode: 'DRY_RUN' }))
                }
                className={`px-2 py-1.5 rounded-lg border text-[11px] font-extrabold inline-flex items-center justify-center gap-1 transition ${
                  configDraft.execution_mode === 'DRY_RUN'
                    ? 'bg-emerald-600 text-white border-emerald-700 shadow-2xs'
                    : 'bg-white text-slate-700 border-slate-300 hover:bg-slate-100'
                }`}
              >
                <ShieldCheck className="h-3.5 w-3.5" />
                <span>DRY-RUN (کاغذی امن)</span>
              </button>

              <button
                type="button"
                data-testid="autopilot-mode-live"
                onClick={() =>
                  setConfigDraft((prev) => ({ ...prev, execution_mode: 'LIVE' }))
                }
                className={`px-2 py-1.5 rounded-lg border text-[11px] font-extrabold inline-flex items-center justify-center gap-1 transition ${
                  configDraft.execution_mode === 'LIVE'
                    ? 'bg-rose-600 text-white border-rose-700 shadow-2xs'
                    : 'bg-white text-slate-700 border-slate-300 hover:bg-slate-100'
                }`}
              >
                <Zap className="h-3.5 w-3.5" />
                <span>LIVE (واقعی)</span>
              </button>
            </div>

            {configDraft.execution_mode === 'LIVE' && !statusData?.kalshi_connected && (
              <div className="rounded-md bg-rose-50 border border-rose-300 px-2 py-1 text-[10px] font-bold text-rose-800">
                ⚠️ کلید Kalshi API هنوز متصل نیست؛ از تب ۲ (اجرای خودکار) کلید حساب را متصل کنید.
              </div>
            )}

            <div className="pt-1.5 border-t border-slate-200 space-y-1 text-[10px] text-slate-700">
              <div className="flex items-center justify-between font-bold">
                <span>قرارداد دائمی هدف:</span>
                <span className="rounded bg-amber-100 border border-amber-300 px-1.5 py-0.5 font-mono font-extrabold text-amber-950 ltr-num">
                  KXAMZNPERP · afp-*
                </span>
              </div>
              <div className="text-slate-600 font-semibold leading-snug">
                سشن معاملاتی: یکشنبه ۱۸:۰۰ تا جمعه ۱۷:۰۰ ET (بازبینی ۱۸:۰۵ عصر، ۰۹:۳۵ صبح و نظارت دوره‌ای با گارد PRE_AUTOPILOT)
              </div>
            </div>
          </div>

          {/* Col 2: Reference Formula Selectors (honoring per-slot saved min_rows) */}
          <div className="rounded-xl border border-slate-200 bg-slate-50/80 p-3 space-y-2.5">
            <div className="font-extrabold text-slate-900">۲. فرمول‌های مرجع پلی‌بوک (با حفظ min_rows اسلات‌ها)</div>

            <div className="space-y-1">
              <label className="block text-[11px] font-bold text-slate-700">
                فرمول افق روزانه (DAILY ← نقشه ۵روزه KXAMZNPERP):
              </label>
              <select
                value={configDraft.daily_chain_id}
                onChange={(e) =>
                  setConfigDraft((prev) => ({ ...prev, daily_chain_id: e.target.value }))
                }
                data-testid="autopilot-daily-chain-select"
                className="h-8 w-full rounded-lg border border-slate-300 bg-white px-2 text-[11px] font-bold text-slate-900 focus:outline-none focus:ring-1 focus:ring-amber-600"
              >
                {renderChainOptions(dailyChains, false)}
              </select>
            </div>

            <div className="space-y-1">
              <label className="block text-[11px] font-bold text-slate-700">
                فرمول افق هفتگی (WEEKLY ← ترند هفتگی KXAMZNPERP):
              </label>
              <select
                value={configDraft.weekly_chain_id}
                onChange={(e) =>
                  setConfigDraft((prev) => ({ ...prev, weekly_chain_id: e.target.value }))
                }
                data-testid="autopilot-weekly-chain-select"
                className="h-8 w-full rounded-lg border border-slate-300 bg-white px-2 text-[11px] font-bold text-slate-900 focus:outline-none focus:ring-1 focus:ring-indigo-600"
              >
                {renderChainOptions(weeklyChains, true)}
              </select>
            </div>

            <div className="rounded-md bg-amber-50/80 border border-amber-200 px-2 py-1 text-[10px] font-semibold text-amber-950">
              در ارزیابی خودکار هر اسلات (کشف ۱ و کشف ۲)، دقیقاً از <span className="font-mono">min_rows</span> ذخیره‌شده همان اسلات در سرور استفاده می‌شود.
            </div>
          </div>

          {/* Col 3: 32-Pattern Playbook Modes (Category 2 & Category 3 — Synced with Tab 2) */}
          <div className="rounded-xl border border-slate-200 bg-slate-50/80 p-3 space-y-2.5">
            <div className="font-extrabold text-slate-900">۳. مدهای پلی‌بوک ۳۲ پترن هفتگی (همگام با تب ۲)</div>

            <div className="space-y-1">
              <label className="block text-[11px] font-bold text-indigo-900">
                مد دسته ۲ (۱۰ پترن بلوکی دوفازی مثل DDUUU):
              </label>
              <select
                value={configDraft.perp_block_mode ?? 'TWO_WAY_FLIP'}
                onChange={(e) =>
                  setConfigDraft((prev) => ({
                    ...prev,
                    perp_block_mode: e.target.value as PerpBlockMode,
                  }))
                }
                data-testid="autopilot-perp-block-mode"
                className="h-8 w-full rounded-lg border border-indigo-300 bg-white px-2 text-[11px] font-bold text-slate-900"
              >
                <option value="TWO_WAY_FLIP">دوطرفه بلوکی (Flip 2+3 · بلوک مخالف ≥۲ روز = ۱.۵x)</option>
                <option value="ONE_WAY_WAIT">تک‌جهته (صبر نقد ۰.۰x در پولبک ← ورود در موج اصلی)</option>
              </select>
            </div>

            <div className="space-y-1">
              <label className="block text-[11px] font-bold text-amber-900">
                مد دسته ۳ (پترن‌های زیگزاگ مثل UDUDU و UDUD):
              </label>
              <select
                value={configDraft.perp_zigzag_mode ?? 'WEEKLY_TREND_OPEN'}
                onChange={(e) =>
                  setConfigDraft((prev) => ({
                    ...prev,
                    perp_zigzag_mode: e.target.value as PerpZigzagMode,
                  }))
                }
                data-testid="autopilot-perp-zigzag-mode"
                className="h-8 w-full rounded-lg border border-amber-300 bg-white px-2 text-[11px] font-bold text-slate-900"
              >
                <option value="WEEKLY_TREND_OPEN">
                  ورود واحد با ترند هفتگی از اوپن P₀ (۳/۳=۲.۰x ، ۲/۳=۱.۰x)
                </option>
                <option value="NO_TRADE">عدم معامله در هفته‌های زیگزاگ (NO_TRADE · ۰.۰x)</option>
              </select>
            </div>

            <div className="rounded-md bg-emerald-50/80 border border-emerald-200 px-2 py-1 text-[10px] font-semibold text-emerald-950">
              دسته ۱ (۱۲ پترن روند خالص ۵-۰ و ۴-۱): نگهداری یکسره در جهت غالب هفته با اهرم ۲.۵x یا ۲.۰x.
            </div>
          </div>

          {/* Col 4: Perp Base Margin Budget ($), Poll Interval, & Hard Leverage Safety */}
          <div className="rounded-xl border border-slate-200 bg-slate-50/80 p-3 space-y-2.5">
            <div className="font-extrabold text-slate-900">۴. بودجه پایه مارجین پرپ ($) و تیک نظارت</div>

            <div className="grid grid-cols-2 gap-2">
              <div>
                <label className="block text-[10px] font-bold text-amber-900 mb-0.5">
                  بودجه پایه پرپ ($)
                </label>
                <input
                  dir="ltr"
                  type="number"
                  min={10}
                  max={100000}
                  step="10"
                  value={configDraft.perp_base_budget_usd ?? 100}
                  onChange={(e) => {
                    const v = Math.max(10, Number(e.target.value) || 100);
                    setConfigDraft((prev) => ({
                      ...prev,
                      perp_base_budget_usd: v,
                      weekly_max_budget_usd: v,
                    }));
                  }}
                  data-testid="autopilot-perp-budget-input"
                  title="بودجه پایه مارجین دلاری KXAMZNPERP (همگام با تب ۲)"
                  className="h-8 w-full rounded-lg border border-amber-400 bg-white px-2 font-mono text-xs font-extrabold text-center ltr-num"
                />
              </div>

              <div>
                <label className="block text-[10px] font-bold text-slate-700 mb-0.5">
                  تیک زمان‌بند (ثانیه)
                </label>
                <input
                  dir="ltr"
                  type="number"
                  min={5}
                  max={3600}
                  step="5"
                  value={configDraft.poll_interval_sec}
                  onChange={(e) =>
                    setConfigDraft((prev) => ({
                      ...prev,
                      poll_interval_sec: Math.max(5, Number(e.target.value) || 60),
                    }))
                  }
                  data-testid="autopilot-poll-interval-input"
                  className="h-8 w-full rounded-lg border border-slate-300 bg-white px-2 font-mono text-xs font-extrabold text-center ltr-num"
                />
              </div>
            </div>

            <div className="text-[10px] text-slate-700 font-semibold leading-snug">
              ارزش پوزیشن با اهرم سقف ۲.۵x:{' '}
              <b className="font-mono ltr-num text-amber-900">
                ${((configDraft.perp_base_budget_usd ?? 100) * 2.5).toFixed(2)}
              </b>{' '}
              | هر قرارداد = <b className="font-mono ltr-num">0.02 AMZN</b>
            </div>

            <label className="flex items-center gap-1.5 font-bold text-slate-700 cursor-pointer pt-0.5 text-[11px]">
              <input
                type="checkbox"
                checked={configDraft.auto_sync_sheets}
                onChange={(e) =>
                  setConfigDraft((prev) => ({
                    ...prev,
                    auto_sync_sheets: e.target.checked,
                  }))
                }
                className="accent-sky-600 h-3.5 w-3.5"
              />
              <span>همگام‌سازی خودکار روزانه Google Sheet</span>
            </label>

            <div className="rounded-lg border border-indigo-200 bg-indigo-50/75 px-2.5 py-1.5 text-[10px] font-bold text-indigo-950 leading-relaxed">
              سقف سخت اهرم: <span className="font-mono ltr-num">≤ 2.5x</span> (زیر سقف ۴.۹x کالشی) · استاپ‌لاس:{' '}
              <span className="font-mono ltr-num">۰</span> · اجرای <span className="font-mono ltr-num">Maker-First (0.02%)</span>
            </div>
          </div>
        </div>

        {/* Save & Run Now Action Bar + Recent Scheduler Events */}
        <div className="flex flex-wrap items-center justify-between gap-2.5 pt-2 border-t border-slate-200">
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => handleSaveConfig()}
              disabled={isSavingConfig}
              data-testid="autopilot-save-config-btn"
              className="h-9 px-4 rounded-lg bg-amber-500 hover:bg-amber-600 text-slate-950 text-xs font-extrabold inline-flex items-center gap-1.5 shadow-xs disabled:opacity-50"
            >
              <Save className="h-4 w-4" />
              <span>{isSavingConfig ? 'در حال ذخیره...' : '💾 ذخیره تنظیمات اتوپایلوت KXAMZNPERP'}</span>
            </button>

            <button
              type="button"
              onClick={handleRunNow}
              disabled={isRunningNow}
              data-testid="autopilot-run-now-btn"
              className="h-9 px-4 rounded-lg bg-slate-900 hover:bg-slate-800 text-amber-300 text-xs font-extrabold inline-flex items-center gap-1.5 shadow-xs disabled:opacity-50"
            >
              <Play className="h-4 w-4" />
              <span>{isRunningNow ? 'در حال اجرای بررسی...' : '⚡ اجرای فوری بررسی الان'}</span>
            </button>
          </div>

          <div className="text-[11px] text-slate-600 font-semibold">
            قفل ضدتکرار Idempotency فعال است: فقط هنگام تغییر هدف (|Δ| ≥ 0.01) و منحصراً روی KXAMZNPERP با پیشوند afp سفارش ثبت می‌شود.
          </div>
        </div>

        {statusData?.recent_events && statusData.recent_events.length > 0 && (
          <div className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 space-y-1 max-h-28 overflow-y-auto text-[11px]">
            <div className="font-extrabold text-slate-700">آخرین رویدادهای زمان‌بند اتوپایلوت:</div>
            {statusData.recent_events.slice(0, 5).map((ev, idx) => (
              <div key={`${ev.timestamp_utc}-${idx}`} className="flex items-start gap-2 text-slate-700">
                <span dir="ltr" className="font-mono text-[10px] text-slate-500 shrink-0 ltr-num">
                  [{ev.timestamp_et}]
                </span>
                <span
                  className={
                    ev.level === 'ERROR'
                      ? 'text-rose-700 font-bold'
                      : ev.level === 'SUCCESS'
                      ? 'text-emerald-800 font-bold'
                      : ev.level === 'WARN'
                      ? 'text-amber-800 font-semibold'
                      : 'text-slate-700'
                  }
                >
                  {ev.message}
                </span>
              </div>
            ))}
          </div>
        )}
      </CollapsibleBox>

      {/* =====================================================================
          BOX 2: 4 DAILY REPORT PERFORMANCE KPI CARDS
         ===================================================================== */}
      <CollapsibleBox
        storageKey="daily_report_kpi_cards"
        testId="daily-report-kpi-box"
        defaultExpanded={true}
        className="rounded-xl border border-slate-200 bg-white shadow-xs overflow-hidden"
        headerClassName="px-3.5 py-2.5 bg-slate-50 hover:bg-slate-100/80 transition-colors"
        bodyClassName="p-3.5 border-t border-slate-200"
        icon={<Activity className="h-4 w-4 text-sky-700" />}
        title="📊 کارت‌های خلاصه عملکرد گزارش روزانه پوزیشن‌ها"
        summaryPills={
          <>
            <span className="rounded bg-sky-100 text-sky-900 border border-sky-300 px-2 py-0.5 text-[10px] font-extrabold">
              باز: <span className="font-mono ltr-num">{kpi.open_count}</span>
            </span>
            <span className="rounded bg-emerald-100 text-emerald-900 border border-emerald-300 px-2 py-0.5 text-[10px] font-extrabold">
              Win Rate: <span className="font-mono ltr-num">{kpi.win_rate_pct.toFixed(1)}%</span>
            </span>
            <span
              className={`rounded border px-2 py-0.5 font-mono text-[10px] font-extrabold ltr-num ${
                kpi.realized_pnl_usd >= 0
                  ? 'bg-emerald-50 text-emerald-900 border-emerald-300'
                  : 'bg-rose-50 text-rose-900 border-rose-300'
              }`}
            >
              Realized: {formatSignedUsd(kpi.realized_pnl_usd)}
            </span>
          </>
        }
      >
        <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-3 text-xs">
          {/* KPI 1: Position Lifecycle Counts */}
          <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-3 flex flex-col justify-between gap-2">
            <div className="text-[11px] font-extrabold text-slate-700">
              ۱. وضعیت پوزیشن‌ها و چرخه‌ها
            </div>
            <div className="flex items-baseline justify-between">
              <span className="text-2xl font-extrabold font-mono text-slate-950 ltr-num">
                {kpi.total_reports}
              </span>
              <span className="text-[11px] font-bold text-sky-800">
                باز فعلی: <b className="font-mono ltr-num">{kpi.open_count}</b>
              </span>
            </div>
            <div className="pt-1.5 border-t border-slate-200/80 flex flex-wrap items-center justify-between gap-1 text-[10px] font-bold text-slate-600">
              <span className="text-emerald-800">Auto-TP: {kpi.tp_hit_count}</span>
              <span>|</span>
              <span className="text-slate-800">تسویه ۱۷:۰۰: {kpi.settled_count}</span>
              <span>|</span>
              <span className="text-amber-800">ردشده: {kpi.skipped_count}</span>
            </div>
          </div>

          {/* KPI 2: Realized Win Rate */}
          <div className="rounded-xl border border-emerald-200 bg-emerald-50/40 p-3 flex flex-col justify-between gap-2">
            <div className="text-[11px] font-extrabold text-emerald-950">
              ۲. درصد برد واقعی پوزیشن‌های بسته‌شده
            </div>
            <div dir="ltr" className="flex items-baseline justify-between">
              <span className="text-2xl font-extrabold font-mono text-emerald-900 ltr-num">
                {kpi.win_rate_pct.toFixed(1)}%
              </span>
              <span className="font-mono text-xs font-extrabold text-slate-800 ltr-num">
                {kpi.win_count}W / {kpi.loss_count}L
              </span>
            </div>
            <div className="pt-1.5 border-t border-emerald-200/70 flex items-center justify-between text-[10px] text-emerald-900 font-semibold">
              <span>کل بسته‌شده: {kpi.closed_count} پوزیشن</span>
              <span>اجراشده کل: {kpi.executed_positions_count}</span>
            </div>
          </div>

          {/* KPI 3: Open Exposure & Unrealized PnL */}
          <div className="rounded-xl border border-sky-200 bg-sky-50/45 p-3 flex flex-col justify-between gap-2">
            <div className="text-[11px] font-extrabold text-sky-950">
              ۳. سرمایه درگیر و سود/زیان شناور لحظه‌ای
            </div>
            <div dir="ltr" className="flex items-baseline justify-between">
              <span className="text-xl font-extrabold font-mono text-slate-950 ltr-num">
                ${kpi.open_exposure_usd.toFixed(2)}
              </span>
              <span
                className={`font-mono text-sm font-extrabold ltr-num ${
                  kpi.unrealized_pnl_usd >= 0 ? 'text-emerald-700' : 'text-rose-700'
                }`}
              >
                {formatSignedUsd(kpi.unrealized_pnl_usd)}
              </span>
            </div>
            <div className="pt-1.5 border-t border-sky-200/70 flex items-center justify-between text-[10px] text-sky-900 font-semibold">
              <span>سرمایه کل واردشده:</span>
              <span dir="ltr" className="font-mono font-bold ltr-num">
                ${kpi.total_invested_usd.toFixed(2)}
              </span>
            </div>
          </div>

          {/* KPI 4: Net Realized PnL & Total Kalshi Fees */}
          <div
            className={`rounded-xl border p-3 flex flex-col justify-between gap-2 ${
              kpi.realized_pnl_usd >= 0
                ? 'border-amber-300 bg-amber-50/50'
                : 'border-rose-200 bg-rose-50/50'
            }`}
          >
            <div className="text-[11px] font-extrabold text-slate-900">
              ۴. سود/زیان خالص تحقق‌یافته (Realized PnL)
            </div>
            <div dir="ltr" className="flex items-baseline justify-between">
              <span
                className={`text-2xl font-extrabold font-mono ltr-num ${
                  kpi.realized_pnl_usd >= 0 ? 'text-emerald-800' : 'text-rose-700'
                }`}
              >
                {formatSignedUsd(kpi.realized_pnl_usd)}
              </span>
              <span className="font-mono text-xs font-bold text-slate-700 ltr-num">
                Net: {formatSignedUsd(kpi.net_total_pnl_usd)}
              </span>
            </div>
            <div className="pt-1.5 border-t border-slate-200/80 flex items-center justify-between text-[10px] text-slate-700 font-semibold">
              <span>کل کارمزدهای کالشی:</span>
              <span dir="ltr" className="font-mono font-bold ltr-num">
                ${kpi.total_fees_usd.toFixed(2)}
              </span>
            </div>
          </div>
        </div>
      </CollapsibleBox>

      {/* =====================================================================
          BOX 3: FULL DAILY POSITION REPORT JOURNAL & INLINE ANATOMY DRAWER
         ===================================================================== */}
      <CollapsibleBox
        storageKey="daily_report_journal_table"
        testId="daily-report-table-box"
        defaultExpanded={true}
        className="rounded-xl border border-slate-200 bg-white shadow-xs overflow-hidden"
        headerClassName="px-3.5 py-2.5 bg-slate-50 hover:bg-slate-100/80 transition-colors"
        bodyClassName="p-0 border-t border-slate-200"
        icon={<FileSpreadsheet className="h-4 w-4 text-amber-700" />}
        title="📋 دفتر گزارش کامل روزانه پوزیشن‌ها و اسنپ‌شات سیگنال‌ها"
        summaryPills={
          <>
            <span
              data-testid="daily-report-table-strategy4-badge"
              className="rounded border border-indigo-300 bg-indigo-50 text-indigo-950 px-2 py-0.5 text-[10px] font-extrabold"
            >
              {statusData?.strategy_badge_fa || PERP_AUTOPILOT_BADGE_FA}
            </span>
            <span className="rounded bg-slate-200 text-slate-900 px-2 py-0.5 font-mono text-[10px] font-extrabold ltr-num">
              {reports.length} گزارش
            </span>
          </>
        }
        headerRight={
          <div className="flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              onClick={handleReconcile}
              disabled={isReconciling}
              data-testid="daily-report-reconcile-btn"
              className="h-7 px-2.5 rounded-lg border border-sky-300 bg-sky-50 hover:bg-sky-100 text-sky-950 text-[11px] font-extrabold inline-flex items-center gap-1 disabled:opacity-50"
            >
              <RefreshCw className={`h-3 w-3 ${isReconciling ? 'animate-spin' : ''}`} />
              <span>↻ همگام‌سازی تسویه و قیمت لحظه‌ای</span>
            </button>

            <button
              type="button"
              onClick={handleDownloadXlsx}
              disabled={isExporting}
              data-testid="daily-report-export-xlsx-btn"
              className="h-7 px-2.5 rounded-lg border border-emerald-400 bg-emerald-600 hover:bg-emerald-700 text-white text-[11px] font-extrabold inline-flex items-center gap-1 shadow-2xs disabled:opacity-50"
            >
              <Download className="h-3 w-3" />
              <span>📥 دانلود اکسل گزارش روزانه (.xlsx)</span>
            </button>
          </div>
        }
      >
        {/* Filter Bar */}
        <div className="p-3 bg-slate-50/90 border-b border-slate-200 flex flex-wrap items-center justify-between gap-2 text-[11px]">
          <div className="flex flex-wrap items-center gap-2">
            {/* Timeframe Filter */}
            <select
              value={filterTimeframe}
              onChange={(e) => setFilterTimeframe(e.target.value)}
              data-testid="daily-report-filter-timeframe"
              className="h-7 rounded-md border border-slate-300 bg-white px-2 font-bold text-slate-800"
            >
              <option value="all">افق: همه (روزانه + هفتگی ← KXAMZNPERP)</option>
              <option value="daily">فقط روزانه (DAILY ← KXAMZNPERP)</option>
              <option value="weekly">فقط هفتگی (WEEKLY ← KXAMZNPERP)</option>
            </select>

            {/* Mode Filter */}
            <select
              value={filterMode}
              onChange={(e) => setFilterMode(e.target.value)}
              data-testid="daily-report-filter-mode"
              className="h-7 rounded-md border border-slate-300 bg-white px-2 font-bold text-slate-800"
            >
              <option value="all">حالت: همه (DRY-RUN + LIVE)</option>
              <option value="DRY_RUN">فقط DRY-RUN (کاغذی)</option>
              <option value="LIVE">فقط LIVE (واقعی)</option>
            </select>

            {/* Status Filter */}
            <select
              value={filterStatus}
              onChange={(e) => setFilterStatus(e.target.value)}
              data-testid="daily-report-filter-status"
              className="h-7 rounded-md border border-slate-300 bg-white px-2 font-bold text-slate-800"
            >
              <option value="all">وضعیت: همه رکوردها</option>
              <option value="open">فقط پوزیشن‌های باز / در رصد</option>
              <option value="settled">فقط بسته‌شده (تغییر پترن / تسویه)</option>
              <option value="skipped">فقط ردشده توسط گیت ایمنی</option>
            </select>

            {/* Source Filter */}
            <select
              value={filterSource}
              onChange={(e) => setFilterSource(e.target.value)}
              data-testid="daily-report-filter-source"
              className="h-7 rounded-md border border-slate-300 bg-white px-2 font-bold text-slate-800"
            >
              <option value="all">منبع: همه (اتوپایلوت + دستی)</option>
              <option value="AUTOPILOT">🤖 فقط ربات اتوپایلوت</option>
              <option value="MANUAL">👆 فقط ثبت دستی کاربر</option>
            </select>
          </div>

          <div className="text-slate-500 font-semibold">
            برای مشاهده کالبدشکافی کامل اعضا، پترن هفتگی KXAMZNPERP، سطوح TP1..TP3 و ریز سفارش‌ها روی هر ردیف کلیک کنید.
          </div>
        </div>

        {/* Main Position Reports Table */}
        {reports.length === 0 ? (
          <div className="p-8 text-center text-xs text-slate-500 space-y-2">
            <div className="font-extrabold text-slate-700">
              {isLoadingReports
                ? 'در حال بارگذاری گزارش‌های روزانه...'
                : 'هنوز هیچ گزارشی با فیلتر فعلی ثبت نشده است.'}
            </div>
            <div>
              می‌توانید از باکس بالا روی دکمه <b>«⚡ اجرای فوری بررسی الان»</b> کلیک کنید یا از تب ۲ یک تست تغییر پوزیشن کاغذی KXAMZNPERP ثبت نمایید.
            </div>
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-xs text-right border-collapse" dir="rtl">
              <thead className="bg-slate-100 border-b border-slate-200 text-slate-700 text-[11px] font-extrabold">
                <tr>
                  <th className="px-2.5 py-2">تاریخ هدف و افق</th>
                  <th className="px-2 py-2">ساعت ثبت (ET) و منبع</th>
                  <th className="px-2.5 py-2">فرمول و توافق اعضا</th>
                  <th className="px-2.5 py-2 text-center">سیگنال و قیمت مرجع P₀</th>
                  <th className="px-2 py-2 text-center">اهرم / ضریب و پترن</th>
                  <th className="px-2.5 py-2">قرارداد KXAMZNPERP (۰.۰۲ سهم)</th>
                  <th className="px-2 py-2 text-center">ارزش معامله و استاپ‌لاس</th>
                  <th className="px-2.5 py-2 text-center">وضعیت / نحوه خروج</th>
                  <th className="px-2.5 py-2 text-center">سود و زیان خالص ($ و ROI %)</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {reports.map((rep) => {
                  const isExp = expandedReportId === rep.report_id;
                  const isUp = rep.predicted_dir === 'UP';
                  const cs = rep.consensus_sizing;
                  const splitFa = toPersianDigits(cs?.barbell_split_label || '60/40');
                  const isPerp =
                    rep.series_ticker === 'KXAMZNPERP' ||
                    rep.strategy_id === 'KXAMZNPERP_WEEKLY_32_PLAYBOOK_V1' ||
                    Boolean(rep.pattern_code);
                  const isDualV1 =
                    rep.strategy_id === 'DUAL_ATM_PULLBACK_V1' ||
                    rep.tranche_code === 'DUAL_V1' ||
                    rep.legs.some((l) => l.role === 'atm_50' || l.role === 'pullback_limit');
                  const effMult = rep.target_leverage ?? cs?.effective_multiplier ?? 1.0;
                  const isClosed =
                    rep.status === 'TP_HIT' ||
                    rep.status === 'SETTLED_WIN' ||
                    rep.status === 'SETTLED_LOSS';
                  const isSkipped =
                    rep.status === 'SKIPPED_LOW_CONSENSUS' ||
                    rep.status === 'SKIPPED_NO_EDGE' ||
                    rep.status === 'SKIPPED_ANTI_CHASE' ||
                    rep.status === 'T2_SKIPPED_ANTI_CHASE' ||
                    rep.status === 'WAITING_FOR_EDGE' ||
                    rep.status === 'WAITING_PULLBACK_ANTI_CHASE' ||
                    rep.status === 'WAITING_FOR_WINDOW' ||
                    rep.status === 'MARKET_DATA_UNAVAILABLE';
                  const canDeleteOrReset =
                    rep.execution_mode === 'DRY_RUN' ||
                    rep.status.startsWith('SKIPPED_') ||
                    rep.status.startsWith('T2_SKIPPED_') ||
                    rep.status.startsWith('WAITING_') ||
                    rep.status === 'MARKET_DATA_UNAVAILABLE';
                  const isDeletingThis = deletingReportId === rep.report_id;
                  const displayPnl = isClosed ? rep.realized_pnl_usd : rep.net_pnl_usd;
                  const legMetas = rep.legs.map((lg) => ({
                    lg,
                    meta: resolveLegStrategy4Meta(lg),
                  }));
                  const totalFreeRollContracts = legMetas.reduce(
                    (acc, item) =>
                      acc + (item.meta.isFreeRoll ? item.meta.tpContracts : 0),
                    0
                  );
                  const totalRunnerContracts = legMetas.reduce(
                    (acc, item) => acc + item.meta.runnerContracts,
                    0
                  );
                  const firstFreeRollLeg = legMetas.find(
                    (item) => item.meta.isFreeRoll && item.meta.tpContracts > 0
                  );

                  return (
                    <React.Fragment key={rep.report_id}>
                      <tr
                        data-testid={`daily-report-row-${rep.report_id}`}
                        onClick={() =>
                          setExpandedReportId((prev) =>
                            prev === rep.report_id ? null : rep.report_id
                          )
                        }
                        className={`cursor-pointer transition-colors ${
                          isExp
                            ? 'bg-amber-50/80'
                            : 'bg-white hover:bg-slate-50/90'
                        }`}
                      >
                        {/* 1. Target Date & Timeframe */}
                        <td className="px-2.5 py-2.5 whitespace-nowrap">
                          <div className="flex items-center gap-1.5">
                            {isExp ? (
                              <ChevronUp className="h-3.5 w-3.5 text-amber-700 shrink-0" />
                            ) : (
                              <ChevronDown className="h-3.5 w-3.5 text-slate-400 shrink-0" />
                            )}
                            <div>
                              <div className="flex items-center gap-1.5">
                                <span className="font-mono font-extrabold text-slate-950 ltr-num">
                                  {rep.target_date}
                                </span>
                                <span
                                  className={`rounded px-1.5 py-0.2 text-[10px] font-extrabold ${
                                    rep.timeframe === 'weekly'
                                      ? 'bg-indigo-100 text-indigo-900'
                                      : 'bg-amber-100 text-amber-950'
                                  }`}
                                >
                                  {rep.timeframe === 'weekly' ? 'هفتگی' : 'روزانه'}
                                </span>
                                {rep.tranche_label && (
                                  <span
                                    className={`rounded border px-1.5 py-0.2 font-mono text-[10px] font-extrabold ltr-num ${
                                      rep.tranche_code === 'T2'
                                        ? 'bg-sky-100 text-sky-950 border-sky-300'
                                        : rep.gift_boost_triggered
                                        ? 'bg-indigo-100 text-indigo-950 border-indigo-300'
                                        : 'bg-emerald-50 text-emerald-950 border-emerald-300'
                                    }`}
                                  >
                                    {rep.tranche_label}
                                  </span>
                                )}
                              </div>
                              <div className="font-mono text-[10px] text-sky-800 font-bold ltr-num">
                                {rep.event_ticker}
                              </div>
                            </div>
                          </div>
                        </td>

                        {/* 2. Created ET & Source / Mode */}
                        <td className="px-2 py-2.5 whitespace-nowrap">
                          <div dir="ltr" className="font-mono text-[11px] font-bold text-slate-800 ltr-num">
                            {rep.created_at_et}
                          </div>
                          <div className="flex items-center gap-1 mt-0.5">
                            <span className="rounded bg-slate-100 border border-slate-300 px-1.5 py-0.2 text-[10px] font-bold text-slate-800">
                              {rep.source === 'AUTOPILOT' ? '🤖 اتوپایلوت' : '👆 دستی'}
                            </span>
                            <span
                              className={`rounded px-1.5 py-0.2 font-mono text-[10px] font-extrabold ${
                                rep.execution_mode === 'LIVE'
                                  ? 'bg-rose-600 text-white'
                                  : 'bg-emerald-100 text-emerald-900 border border-emerald-300'
                              }`}
                            >
                              {rep.execution_mode}
                            </span>
                          </div>
                        </td>

                        {/* 3. Formula & Member Consensus */}
                        <td className="px-2.5 py-2.5 max-w-[230px]">
                          <div className="font-extrabold text-slate-900 truncate" title={rep.chain_name}>
                            {rep.chain_name}
                          </div>
                          <div className="flex items-center gap-1.5 text-[10px] text-slate-600 mt-0.5">
                            <span className="rounded bg-slate-100 border border-slate-300 px-1.5 py-0.2 font-bold">
                              توافق: <span className="font-mono ltr-num">{cs?.vote_ratio_label || '—'}</span> ({cs?.tier || 'FULL'})
                            </span>
                            <span className="font-mono ltr-num">N={rep.unique_twins_count}</span>
                          </div>
                        </td>

                        {/* 4. Signal & TP2 Median on Entry P0 */}
                        <td className="px-2.5 py-2.5 text-center whitespace-nowrap">
                          <div className="inline-flex items-center gap-1.5">
                            <span
                              className={`inline-flex items-center gap-0.5 rounded px-1.5 py-0.5 font-mono text-[10px] font-extrabold ${
                                isUp
                                  ? 'bg-emerald-100 text-emerald-900 border border-emerald-300'
                                  : 'bg-rose-100 text-rose-900 border border-rose-300'
                              }`}
                            >
                              {isUp ? (
                                <TrendingUp className="h-3 w-3" />
                              ) : (
                                <TrendingDown className="h-3 w-3" />
                              )}
                              <span>{rep.predicted_dir}</span>
                            </span>
                            <span dir="ltr" className="font-mono text-[11px] font-bold text-slate-700 ltr-num">
                              P₀:${formatPrice(rep.anchor_price_p0 ?? rep.base_price)}
                            </span>
                          </div>
                          {rep.tp2 && (
                            <div dir="ltr" className="font-mono text-[11px] font-extrabold text-slate-950 ltr-num mt-0.5">
                              TP2 ★ ${formatPrice(rep.tp2.price)} ({formatSignedPct(rep.tp2.pct)})
                            </div>
                          )}
                          {isPerp && rep.share_price_usd ? (
                            <div dir="ltr" className="font-mono text-[10px] font-bold text-amber-800 ltr-num mt-0.5">
                              AMZN:${formatPrice(rep.share_price_usd)} · 0.02sh:$
                              {(rep.contract_price_usd ?? rep.share_price_usd * 0.02).toFixed(4)}
                            </div>
                          ) : null}
                        </td>

                        {/* 5. Target Leverage & 32-Pattern Code */}
                        <td className="px-2 py-2.5 text-center whitespace-nowrap">
                          <div className="font-mono text-xs font-extrabold text-slate-900 ltr-num">
                            {effMult.toFixed(2)}x
                          </div>
                          {isPerp ? (
                            <>
                              <div
                                dir="ltr"
                                className="font-mono text-[10px] font-extrabold text-amber-950 ltr-num"
                              >
                                {rep.pattern_code || 'PERP'}
                              </div>
                              <div className="text-[9px] font-bold text-indigo-800 mt-0.5">
                                {rep.perp_category || 'KXAMZNPERP'}
                              </div>
                            </>
                          ) : (
                            <>
                              <div className="text-[10px] font-bold text-amber-900">
                                {isDualV1 ? `دو پوزیشنی ${splitFa}` : `هیبرید ${splitFa}`}
                              </div>
                              {rep.legs.length > 0 && (
                                <div className="text-[9px] font-bold text-indigo-800 mt-0.5">
                                  {toPersianDigits(rep.legs.length)} پله فعال
                                </div>
                              )}
                            </>
                          )}
                        </td>

                        {/* 6. KXAMZNPERP 0.02-Share Contracts (or Legacy Legs) */}
                        <td className="px-2.5 py-2.5 whitespace-nowrap">
                          {isPerp ? (
                            <div dir="ltr" className="font-mono text-[11px] text-slate-900 ltr-num space-y-0.5">
                              <div className="flex items-center gap-1 flex-wrap">
                                <span
                                  className={`px-1.5 py-0.2 rounded text-[9px] font-extrabold ${
                                    (rep.delta_contracts ?? 0) >= 0
                                      ? 'bg-emerald-100 text-emerald-900'
                                      : 'bg-rose-100 text-rose-900'
                                  }`}
                                >
                                  {(rep.delta_contracts ?? 0) >= 0 ? 'BID' : 'ASK'}
                                </span>
                                <span className="font-extrabold">
                                  {Math.abs(rep.delta_contracts ?? rep.legs[0]?.contracts ?? 0).toFixed(2)}×
                                </span>
                                <span className="font-semibold text-amber-900">KXAMZNPERP</span>
                                {rep.contract_price_usd ? (
                                  <span className="text-slate-600">@${rep.contract_price_usd.toFixed(4)}</span>
                                ) : null}
                              </div>
                              {typeof rep.target_contracts === 'number' && (
                                <div className="text-[10px] text-slate-600 font-bold">
                                  Target: {rep.target_contracts >= 0 ? '+' : ''}
                                  {rep.target_contracts.toFixed(2)} (0.02 AMZN)
                                </div>
                              )}
                            </div>
                          ) : legMetas.length > 0 ? (
                            <div className="space-y-0.5">
                              {legMetas.map(({ lg, meta }, legIdx) => (
                                <div
                                  key={`${rep.report_id}-${lg.ticker}-${lg.role}-${legIdx}`}
                                  dir="ltr"
                                  className="font-mono text-[11px] text-slate-900 ltr-num flex items-center gap-1 flex-wrap"
                                >
                                  <span className="text-[9px] font-extrabold text-slate-400">
                                    L{legIdx + 1}
                                  </span>
                                  <span className="font-extrabold">{lg.contracts}×</span>
                                  <span
                                    className={`px-1 rounded text-[9px] font-extrabold ${
                                      lg.side === 'YES'
                                        ? 'bg-emerald-100 text-emerald-900'
                                        : 'bg-rose-100 text-rose-900'
                                    }`}
                                  >
                                    {lg.side}
                                  </span>
                                  <span className="font-semibold">{lg.strike_display}</span>
                                  <span className="text-slate-500">@{lg.entry_price_cents}¢</span>
                                  <span
                                    className={`px-1 rounded text-[9px] font-extrabold ${
                                      meta.evPct >= 15
                                        ? 'bg-teal-50 text-teal-900 border border-teal-200'
                                        : 'bg-slate-100 text-slate-700'
                                    }`}
                                  >
                                    EV/$:{meta.evPct >= 0 ? '+' : ''}
                                    {meta.evPct.toFixed(1)}%
                                  </span>
                                </div>
                              ))}
                            </div>
                          ) : (
                            <span className="text-[11px] text-slate-400">بدون سفارش</span>
                          )}
                        </td>

                        {/* 7. Notional Cost & Zero Stop-Loss */}
                        <td className="px-2 py-2.5 text-center whitespace-nowrap font-mono ltr-num">
                          {legMetas.length > 0 ? (
                            <div className="space-y-0.5">
                              <div className="font-extrabold text-slate-950">
                                ${rep.total_cost_usd.toFixed(2)}
                              </div>
                              {isPerp ? (
                                <div className="text-[9px] text-emerald-900 font-extrabold">
                                  🛡️ سقف ≤ ۲.۵x · بدون SL
                                </div>
                              ) : totalFreeRollContracts > 0 ? (
                                <div className="text-[10px] font-extrabold text-amber-900 bg-amber-50 border border-amber-200 rounded px-1.5 py-0.2 inline-block">
                                  Free-Roll: {totalFreeRollContracts}×
                                  {firstFreeRollLeg?.lg.auto_tp_cents
                                    ? ` @${firstFreeRollLeg.lg.auto_tp_cents}¢`
                                    : ''}
                                </div>
                              ) : (
                                <div className="text-[9px] text-teal-900 font-extrabold">
                                  🔒 بدون TP (تسویه ۱۷:۰۰)
                                </div>
                              )}
                              {totalRunnerContracts > 0 && !isPerp && (
                                <div className="text-[10px] font-extrabold text-indigo-900 bg-indigo-50 border border-indigo-200 rounded px-1.5 py-0.2 block">
                                  Runner: {totalRunnerContracts}× → $1.00
                                </div>
                              )}
                            </div>
                          ) : (
                            <span className="text-slate-400">$0.00</span>
                          )}
                        </td>

                        {/* 8. Status / Exit Mode + Unlock / Delete Test Button */}
                        <td className="px-2.5 py-2.5 text-center whitespace-nowrap">
                          <div className="inline-flex flex-col items-center gap-1">
                            <span
                              className={`inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-[10px] font-extrabold ${statusBadgeStyle(
                                rep.status
                              )}`}
                            >
                              <span>{rep.status_label_fa || rep.status}</span>
                            </span>
                            {canDeleteOrReset && (
                              <button
                                type="button"
                                data-testid={`daily-report-delete-btn-${rep.report_id}`}
                                disabled={isDeletingThis}
                                onClick={(e) => {
                                  e.stopPropagation();
                                  handleDeleteReport(rep);
                                }}
                                title="بازنشانی قفل ضدتکرار و حذف رکورد تست / ردشده"
                                className="px-1.5 py-0.5 rounded border border-amber-300 bg-amber-50 hover:bg-rose-50 hover:border-rose-300 hover:text-rose-800 text-amber-950 text-[10px] font-extrabold inline-flex items-center gap-0.5 transition-colors disabled:opacity-50"
                              >
                                <span>
                                  {isDeletingThis ? 'در حال حذف...' : '🔓 ریست قفل / حذف تست'}
                                </span>
                              </button>
                            )}
                          </div>
                        </td>

                        {/* 9. Net PnL & ROI % */}
                        <td className="px-2.5 py-2.5 text-center whitespace-nowrap font-mono ltr-num">
                          {isSkipped ? (
                            <span className="text-[11px] text-slate-400">—</span>
                          ) : (
                            <>
                              <div
                                className={`font-extrabold text-xs ${
                                  (displayPnl || 0) > 0
                                    ? 'text-emerald-700'
                                    : (displayPnl || 0) < 0
                                    ? 'text-rose-700'
                                    : 'text-slate-700'
                                }`}
                              >
                                {formatSignedUsd(displayPnl)}
                              </div>
                              <div className="text-[10px] text-slate-500">
                                {isClosed ? 'قطعی' : 'شناور'} · {formatSignedPct(rep.roi_pct)}
                              </div>
                            </>
                          )}
                        </td>
                      </tr>

                      {/* INLINE EXPANDABLE FULL POSITION REPORT CARD */}
                      {isExp && (
                        <tr
                          data-testid={`daily-report-inline-detail-${rep.report_id}`}
                          className="bg-amber-50/35"
                        >
                          <td colSpan={9} className="p-4 border-t border-b border-amber-300">
                            <div className="space-y-3.5 text-xs">
                              {/* Detail Header */}
                              <div className="flex flex-wrap items-center justify-between gap-2 pb-2 border-b border-amber-200">
                                <div className="flex flex-wrap items-center gap-2">
                                  <Target className="h-4 w-4 text-amber-700" />
                                  <span className="font-extrabold text-slate-950 text-sm">
                                    کالبدشکافی کامل گزارش پوزیشن {rep.target_date} ({rep.event_ticker})
                                  </span>
                                  <span className="rounded bg-white border border-slate-300 px-2 py-0.5 font-mono text-[10px] text-slate-600 ltr-num">
                                    ID: {rep.report_id}
                                  </span>
                                  {rep.settlement_gold_price !== null && (
                                    <span className="rounded bg-slate-900 text-cyan-300 px-2 py-0.5 font-mono text-[11px] font-extrabold ltr-num">
                                      تسویه آمازون ۱۷:۰۰: ${formatPrice(rep.settlement_gold_price)}
                                    </span>
                                  )}
                                </div>

                                <div className="flex flex-wrap items-center gap-1.5">
                                  {canDeleteOrReset && (
                                    <button
                                      type="button"
                                      data-testid={`daily-report-detail-delete-btn-${rep.report_id}`}
                                      disabled={isDeletingThis}
                                      onClick={() => handleDeleteReport(rep)}
                                      className="px-2.5 py-1 rounded-lg border border-amber-300 bg-amber-50 hover:bg-rose-50 hover:border-rose-300 hover:text-rose-800 text-amber-950 text-[11px] font-extrabold inline-flex items-center gap-1 transition-colors disabled:opacity-50"
                                    >
                                      <span>
                                        {isDeletingThis
                                          ? 'در حال حذف...'
                                          : '🔓 ریست قفل / حذف تست'}
                                      </span>
                                    </button>
                                  )}

                                  {onJumpToTargetDate && (
                                    <button
                                      type="button"
                                      onClick={() =>
                                        onJumpToTargetDate(rep.timeframe, rep.target_date)
                                      }
                                      className="px-2.5 py-1 rounded-lg border border-sky-300 bg-sky-50 hover:bg-sky-100 text-sky-900 text-[11px] font-extrabold inline-flex items-center gap-1"
                                    >
                                      <span>بازکردن این تاریخ در تب اجرای خودکار</span>
                                      <ExternalLink className="h-3 w-3" />
                                    </button>
                                  )}
                                </div>
                              </div>

                              {/* Section A: 4 Empirical Target Levels Snapshot at Entry P0 */}
                              <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2.5">
                                <div className="rounded-lg border border-teal-200 bg-white p-2.5">
                                  <div className="text-[10px] font-extrabold text-teal-900">
                                    TP1 · لنگر امن (P25) روی P₀=${formatPrice(rep.base_price)}
                                  </div>
                                  <div dir="ltr" className="font-mono text-sm font-extrabold text-teal-950 ltr-num mt-0.5">
                                    {rep.tp1
                                      ? `$${formatPrice(rep.tp1.price)} (${formatSignedPct(rep.tp1.pct)})`
                                      : '—'}
                                  </div>
                                </div>

                                <div className="rounded-lg border-2 border-amber-400 bg-white p-2.5">
                                  <div className="text-[10px] font-extrabold text-amber-950">
                                    ★ TP2 · تارگت میانه ۱۷:۰۰ (Median)
                                  </div>
                                  <div dir="ltr" className="font-mono text-sm font-extrabold text-slate-950 ltr-num mt-0.5">
                                    {rep.tp2
                                      ? `$${formatPrice(rep.tp2.price)} (${formatSignedPct(rep.tp2.pct)})`
                                      : '—'}
                                  </div>
                                </div>

                                <div className="rounded-lg border border-indigo-200 bg-white p-2.5">
                                  <div className="text-[10px] font-extrabold text-indigo-900">
                                    TP3 · اسنایپر باربل (P75)
                                  </div>
                                  <div dir="ltr" className="font-mono text-sm font-extrabold text-indigo-950 ltr-num mt-0.5">
                                    {rep.tp3
                                      ? `$${formatPrice(rep.tp3.price)} (${formatSignedPct(rep.tp3.pct)})`
                                      : '—'}
                                  </div>
                                </div>

                                <div className="rounded-lg border border-rose-200 bg-white p-2.5">
                                  <div className="text-[10px] font-extrabold text-rose-900">
                                    مرز خلاف‌جهت (Adverse) · همزاد یکتا N={rep.unique_twins_count}
                                  </div>
                                  <div dir="ltr" className="font-mono text-sm font-extrabold text-rose-950 ltr-num mt-0.5">
                                    {rep.adverse_bound
                                      ? `$${formatPrice(rep.adverse_bound.price)} (${formatSignedPct(
                                          rep.adverse_bound.pct
                                        )})`
                                      : '—'}
                                  </div>
                                </div>
                              </div>

                              {/* Section B: Member Formula Votes Anatomy at Entry */}
                              {rep.member_votes && rep.member_votes.length > 0 && (
                                <div className="rounded-lg border border-slate-200 bg-white p-2.5 space-y-2">
                                  <div className="flex flex-wrap items-center justify-between gap-2">
                                    <span className="font-extrabold text-slate-900">
                                      کالبدشکافی آرای اعضای فرمول در لحظه ورود ({cs?.effective_badge_text || cs?.badge_text}):
                                    </span>
                                    <span dir="ltr" className="font-mono text-[11px] text-slate-600 ltr-num">
                                      Twins: {rep.up_twins} UP / {rep.down_twins} DOWN ({rep.confidence_pct.toFixed(1)}%)
                                    </span>
                                  </div>
                                  <div className="flex flex-wrap items-center gap-2">
                                    {rep.member_votes.map((mv, mIdx) => (
                                      <div
                                        key={`${mv.chain_id}-${mIdx}`}
                                        className={`rounded-lg border px-2.5 py-1.5 text-[11px] flex items-center gap-1.5 ${
                                          mv.is_aligned
                                            ? 'bg-emerald-50/80 border-emerald-300 text-emerald-950'
                                            : 'bg-rose-50/70 border-rose-300 text-rose-950'
                                        }`}
                                      >
                                        <span className="font-extrabold">
                                          {mv.short_label || mv.name}:
                                        </span>
                                        <span className="font-mono font-extrabold ltr-num">
                                          {mv.predicted_dir} {mv.confidence_pct.toFixed(0)}%
                                        </span>
                                        <span className="font-mono text-[10px] text-slate-500 ltr-num">
                                          ({mv.up_count}U/{mv.down_count}D)
                                        </span>
                                        <span className="text-[10px] font-extrabold">
                                          {mv.is_aligned ? '✓ هم‌سو' : '✕ اقلیت'}
                                        </span>
                                      </div>
                                    ))}
                                  </div>
                                </div>
                              )}

                              {/* Section C: Strike Order Legs Breakdown Table */}
                              {rep.legs && rep.legs.length > 0 && (
                                <div className="rounded-lg border border-slate-200 bg-white overflow-hidden">
                                  <div className="px-3 py-2 bg-slate-100 border-b border-slate-200 flex flex-wrap items-center justify-between gap-2 font-extrabold text-slate-800">
                                    <span>
                                      جدول ریز پایه‌های سفارش و استرایک‌های کالشی ({rep.legs.length} پله)
                                    </span>
                                    <span className="rounded border border-indigo-300 bg-indigo-50 text-indigo-950 px-2 py-0.5 text-[10px]">
                                      {rep.strategy_badge_fa || PERP_AUTOPILOT_BADGE_FA}
                                    </span>
                                  </div>
                                  <div className="overflow-x-auto">
                                    <table className="w-full text-[11px] text-right" dir="rtl">
                                      <thead className="bg-slate-50 border-b border-slate-200 font-bold text-slate-700">
                                        <tr>
                                          <th className="px-2.5 py-1.5">نقش پله و تیکر رسمی کالشی</th>
                                          <th className="px-2 py-1.5 text-center">سمت</th>
                                          <th className="px-2 py-1.5 text-center">تعداد (خام ← تعدیل)</th>
                                          <th className="px-2 py-1.5 text-center">خرید / لیمیت (¢)</th>
                                          <th className="px-2 py-1.5 text-center">Fair Value ¢ (x/N)</th>
                                          <th className="px-2 py-1.5 text-center">Net Edge ¢ و EV/$</th>
                                          <th className="px-2 py-1.5 text-center">کارمزد / هزینه پرشده ($)</th>
                                          <th className="px-2 py-1.5 text-center">وضعیت خروج / انقضای ۱۱:۳۰</th>
                                          <th className="px-2 py-1.5 text-center">نگهداری تا تسویه ۱۷:۰۰</th>
                                          <th className="px-2 py-1.5 text-center">Bid فعلی / خروج</th>
                                          <th className="px-2.5 py-1.5 text-center">وضعیت و PnL پایه</th>
                                        </tr>
                                      </thead>
                                      <tbody className="divide-y divide-slate-100">
                                        {rep.legs.map((lg, lIdx) => {
                                          const legMeta = resolveLegStrategy4Meta(lg);
                                          const legClosed =
                                            lg.leg_status === 'TP_HIT' ||
                                            lg.leg_status === 'SETTLED_WIN' ||
                                            lg.leg_status === 'SETTLED_LOSS';
                                          const legPnl =
                                            lg.leg_status === 'FREEROLL_RUNNER'
                                              ? (lg.realized_pnl_usd || 0) +
                                                (lg.unrealized_pnl_usd || 0)
                                              : lg.leg_status === 'CANCELED'
                                              ? 0
                                              : legClosed
                                              ? lg.realized_pnl_usd
                                              : lg.unrealized_pnl_usd;
                                          return (
                                            <tr key={`${lg.ticker}-${lIdx}`}>
                                              <td className="px-2.5 py-1.5">
                                                <div className="font-extrabold text-slate-900 flex items-center gap-1.5 flex-wrap">
                                                  <span>{lg.role_label}</span>
                                                  {lg.bucket_label ? (
                                                    <span className="font-mono text-[10px] text-slate-500 ltr-num">
                                                      [{lg.bucket_label}]
                                                    </span>
                                                  ) : null}
                                                  {legMeta.pullbackBadge && (
                                                    <span
                                                      className={`rounded border px-1.5 py-0.2 font-mono text-[9px] font-extrabold ltr-num ${legMeta.pullbackBadge.cls}`}
                                                    >
                                                      {legMeta.pullbackBadge.text}
                                                    </span>
                                                  )}
                                                </div>
                                                <div dir="ltr" className="font-mono text-[10px] text-sky-800 ltr-num">
                                                  {lg.ticker} ({lg.strike_display})
                                                </div>
                                              </td>
                                              <td className="px-2 py-1.5 text-center font-mono font-extrabold">
                                                <span
                                                  className={`px-1.5 py-0.5 rounded ${
                                                    lg.side === 'YES'
                                                      ? 'bg-emerald-100 text-emerald-900'
                                                      : 'bg-rose-100 text-rose-900'
                                                  }`}
                                                >
                                                  {lg.side}
                                                </span>
                                              </td>
                                              <td className="px-2 py-1.5 text-center font-mono ltr-num">
                                                {lg.leg_status === 'CANCELED' ? (
                                                  <span className="text-slate-400">
                                                    0× (لغو {lg.canceled_contracts ?? lg.requested_contracts ?? 0}×)
                                                  </span>
                                                ) : lg.raw_contracts !== lg.contracts ? (
                                                  <span>
                                                    <span className="text-slate-400">
                                                      {lg.raw_contracts}×
                                                    </span>{' '}
                                                    ➔ <b>{lg.contracts}×</b>
                                                  </span>
                                                ) : (
                                                  <b>{lg.contracts}×</b>
                                                )}
                                              </td>
                                              <td className="px-2 py-1.5 text-center font-mono font-bold ltr-num">
                                                {lg.entry_price_cents}¢
                                              </td>
                                              <td className="px-2 py-1.5 text-center font-mono ltr-num">
                                                <b>{lg.fair_cents.toFixed(1)}¢</b>{' '}
                                                <span className="text-slate-500">
                                                  ({lg.win_twins}/{lg.total_twins})
                                                </span>
                                              </td>
                                              <td className="px-2 py-1.5 text-center font-mono font-bold text-emerald-800 ltr-num">
                                                <div>
                                                  {lg.net_edge_cents >= 0 ? '+' : ''}
                                                  {lg.net_edge_cents.toFixed(1)}¢
                                                </div>
                                                <div className="text-[10px] text-teal-900">
                                                  EV/$:{legMeta.evPct >= 0 ? '+' : ''}
                                                  {legMeta.evPct.toFixed(1)}%
                                                </div>
                                              </td>
                                              <td className="px-2 py-1.5 text-center font-mono ltr-num">
                                                <div>
                                                  ${lg.fee_dollars.toFixed(2)} /{' '}
                                                  <b>${lg.total_cost_usd.toFixed(2)}</b>
                                                </div>
                                                {lg.leg_status === 'RESTING' &&
                                                  (lg.committed_cost_usd ?? 0) > 0 && (
                                                    <div className="text-[9px] text-amber-900 font-bold">
                                                      (تعهد: ${lg.committed_cost_usd!.toFixed(2)})
                                                    </div>
                                                  )}
                                              </td>
                                              <td className="px-2 py-1.5 text-center font-mono font-bold text-amber-900 ltr-num">
                                                {lg.auto_tp_cents && legMeta.tpContracts > 0 ? (
                                                  <span className="inline-block rounded bg-amber-50 border border-amber-200 px-1.5 py-0.5 text-[10px]">
                                                    {legMeta.isFreeRoll ? 'Free-Roll: ' : 'TP: '}
                                                    {legMeta.tpContracts}× @{lg.auto_tp_cents}¢
                                                  </span>
                                                ) : legMeta.pullbackBadge ? (
                                                  <span
                                                    className={`inline-block rounded border px-1.5 py-0.5 text-[10px] ${legMeta.pullbackBadge.cls}`}
                                                  >
                                                    {legMeta.pullbackBadge.text}
                                                  </span>
                                                ) : (
                                                  <span className="text-[10px] text-teal-900 font-extrabold">
                                                    🔒 بدون TP (تسویه ۱۷:۰۰)
                                                  </span>
                                                )}
                                              </td>
                                              <td className="px-2 py-1.5 text-center font-mono font-bold text-indigo-900 ltr-num">
                                                {legMeta.runnerContracts > 0 ? (
                                                  <span className="inline-block rounded bg-indigo-50 border border-indigo-200 px-1.5 py-0.5 text-[10px]">
                                                    {legMeta.runnerContracts}× → $1.00 ($0 Exit)
                                                  </span>
                                                ) : (
                                                  <span className="text-slate-400">0×</span>
                                                )}
                                              </td>
                                              <td className="px-2 py-1.5 text-center font-mono ltr-num">
                                                {lg.exit_price_cents !== null
                                                  ? `خروج: ${lg.exit_price_cents}¢`
                                                  : lg.current_bid_cents !== null
                                                  ? `Bid: ${lg.current_bid_cents}¢`
                                                  : '—'}
                                              </td>
                                              <td className="px-2.5 py-1.5 text-center font-mono ltr-num">
                                                <span className="font-bold">{lg.leg_status}</span>
                                                {' · '}
                                                <b
                                                  className={
                                                    (legPnl || 0) >= 0
                                                      ? 'text-emerald-700'
                                                      : 'text-rose-700'
                                                  }
                                                >
                                                  {formatSignedUsd(legPnl)}
                                                </b>
                                              </td>
                                            </tr>
                                          );
                                        })}
                                      </tbody>
                                    </table>
                                  </div>
                                </div>
                              )}

                              {/* Section D: Timestamped Bot Decision Audit Log */}
                              <div className="rounded-lg border border-slate-200 bg-white p-2.5 space-y-1">
                                <div className="font-extrabold text-slate-800 flex items-center gap-1.5">
                                  {rep.status.startsWith('SKIPPED') ? (
                                    <ShieldAlert className="h-3.5 w-3.5 text-amber-600" />
                                  ) : (
                                    <CheckCircle2 className="h-3.5 w-3.5 text-emerald-600" />
                                  )}
                                  <span>لاگ تصمیم‌گیری و چرخه عمر پوزیشن:</span>
                                </div>
                                {(rep.decision_log || []).map((line, idx) => (
                                  <div key={idx} className="text-[11px] text-slate-700 leading-relaxed">
                                    • {line}
                                  </div>
                                ))}
                              </div>
                            </div>
                          </td>
                        </tr>
                      )}
                    </React.Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </CollapsibleBox>
    </div>
  );
};
