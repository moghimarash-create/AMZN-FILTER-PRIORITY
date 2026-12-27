import React, { useCallback, useEffect, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  ArrowLeftRight,
  CheckCircle2,
  DollarSign,
  ExternalLink,
  KeyRound,
  Layers,
  Play,
  Power,
  RefreshCw,
  RotateCcw,
  Shield,
  TrendingDown,
  TrendingUp,
} from 'lucide-react';
import { api } from '../api';
import {
  AutoPilotExecutionMode,
  KalshiStatusResponse,
  PerpBlockMode,
  PerpPatternCategory,
  PerpPlaybookSnapshot,
  PerpZigzagMode,
} from '../types';
import { CollapsibleBox } from './CollapsibleBox';

interface Props {
  profileId?: string;
  targetDate: string;
  onChangeTargetDate?: (nextDate: string) => void;
}

function categoryBadgeClasses(cat: PerpPatternCategory, zigzagMode?: PerpZigzagMode): string {
  if (cat === 'TREND_HOLD') {
    return 'bg-emerald-100 text-emerald-950 border-emerald-400';
  }
  if (cat === 'BLOCK_INFLECTION') {
    return 'bg-amber-100 text-amber-950 border-amber-400';
  }
  if (zigzagMode === 'NO_TRADE') {
    return 'bg-slate-200 text-slate-800 border-slate-400';
  }
  return 'bg-indigo-100 text-indigo-950 border-indigo-400';
}

function positionBadgeClasses(sign: number): string {
  if (sign > 0) return 'bg-emerald-600 text-white border-emerald-700';
  if (sign < 0) return 'bg-rose-600 text-white border-rose-700';
  return 'bg-slate-200 text-slate-700 border-slate-300';
}

function formatSignedContracts(val: number): string {
  if (Math.abs(val) < 1e-6) return '0.00';
  return `${val > 0 ? '+' : ''}${val.toFixed(2)}`;
}

function formatSignedUsd(val: number): string {
  if (Math.abs(val) < 1e-6) return '$0.00';
  return `${val > 0 ? '+' : '-'}$${Math.abs(val).toFixed(2)}`;
}

export const PerpPlaybookPanel: React.FC<Props> = ({
  profileId,
  targetDate,
  onChangeTargetDate,
}) => {
  const [snapshot, setSnapshot] = useState<PerpPlaybookSnapshot | null>(null);
  const [loading, setLoading] = useState<boolean>(false);
  const [busyAction, setBusyAction] = useState<boolean>(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [feedbackMsg, setFeedbackMsg] = useState<string | null>(null);

  const [uiExecMode, setUiExecMode] = useState<AutoPilotExecutionMode>('DRY_RUN');
  const [autopilotEnabled, setAutopilotEnabled] = useState<boolean>(false);
  const [confirmLive, setConfirmLive] = useState<boolean>(false);
  const [budgetInput, setBudgetInput] = useState<string>('100');
  const [blockMode, setBlockMode] = useState<PerpBlockMode>('TWO_WAY_FLIP');
  const [zigzagMode, setZigzagMode] = useState<PerpZigzagMode>('WEEKLY_TREND_OPEN');

  const [kalshiStatus, setKalshiStatus] = useState<KalshiStatusResponse | null>(null);
  const [showKalshiAuthBox, setShowKalshiAuthBox] = useState<boolean>(false);
  const [apiKeyIdDraft, setApiKeyIdDraft] = useState<string>('');
  const [privateKeyDraft, setPrivateKeyDraft] = useState<string>('');
  const [kalshiEnvDraft, setKalshiEnvDraft] = useState<'prod' | 'demo'>('prod');

  const fetchPlaybook = useCallback(
    async (opts?: {
      dateOverride?: string;
      modeOverride?: PerpBlockMode;
      zigzagOverride?: PerpZigzagMode;
      budgetOverride?: number;
      forceRefresh?: boolean;
    }) => {
      setLoading(true);
      setErrorMsg(null);
      try {
        const [res, kSt] = await Promise.all([
          api.getPerpPlaybook({
            profile_id: profileId,
            target_date: opts?.dateOverride ?? (targetDate || undefined),
            block_mode: opts?.modeOverride,
            zigzag_mode: opts?.zigzagOverride,
            base_budget_usd: opts?.budgetOverride,
            force_refresh: opts?.forceRefresh,
          }),
          api.getKalshiStatus().catch(() => null),
        ]);
        setSnapshot(res);
        setBlockMode(res.block_mode);
        setZigzagMode(res.zigzag_mode || res.playbook?.zigzag_mode || 'WEEKLY_TREND_OPEN');
        setBudgetInput(String(res.base_budget_usd));
        setUiExecMode((res.execution_mode as AutoPilotExecutionMode) || 'DRY_RUN');
        setAutopilotEnabled(Boolean(res.autopilot_enabled));
        if (kSt) {
          setKalshiStatus(kSt);
          setKalshiEnvDraft(kSt.env || 'prod');
        }
      } catch (err) {
        setErrorMsg(err instanceof Error ? err.message : 'خطا در دریافت پلی‌بوک هفتگی KXAMZNPERP');
      } finally {
        setLoading(false);
      }
    },
    [profileId, targetDate]
  );

  useEffect(() => {
    fetchPlaybook();
  }, [fetchPlaybook]);

  const handleToggleAutopilotEnabled = async () => {
    if (busyAction) return;
    const nextEnabled = !autopilotEnabled;
    setBusyAction(true);
    setErrorMsg(null);
    setFeedbackMsg(null);
    try {
      const res = await api.savePerpConfig({
        profile_id: profileId,
        target_date: snapshot?.selected_date || targetDate || undefined,
        enabled: nextEnabled,
      });
      setSnapshot(res.snapshot);
      setAutopilotEnabled(Boolean(res.config.enabled));
      setUiExecMode(res.config.execution_mode);
      setFeedbackMsg(
        res.config.enabled
          ? `زمان‌بند خودکار پس‌زمینه KXAMZNPERP در حالت ${res.config.execution_mode} فعال شد.`
          : 'زمان‌بند خودکار پس‌زمینه KXAMZNPERP خاموش شد.'
      );
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'خطا در تغییر وضعیت اتوپایلوت');
    } finally {
      setBusyAction(false);
    }
  };

  const handleSwitchExecMode = async (nextExecMode: AutoPilotExecutionMode) => {
    if (nextExecMode === uiExecMode || busyAction) return;
    setConfirmLive(false);
    if (nextExecMode === 'LIVE' && !kalshiStatus?.connected && !snapshot?.live_account?.connected) {
      setUiExecMode('LIVE');
      setShowKalshiAuthBox(true);
      setErrorMsg('برای ذخیره حالت LIVE در سرور، ابتدا کلید Kalshi API خود را متصل کنید.');
      return;
    }
    setBusyAction(true);
    setErrorMsg(null);
    setFeedbackMsg(null);
    try {
      const res = await api.savePerpConfig({
        profile_id: profileId,
        target_date: snapshot?.selected_date || targetDate || undefined,
        execution_mode: nextExecMode,
      });
      setSnapshot(res.snapshot);
      setUiExecMode(res.config.execution_mode);
      setFeedbackMsg(
        nextExecMode === 'LIVE'
          ? 'حالت اجرای سرور روی LIVE (سفارش واقعی KXAMZNPERP با پیشوند afp) ذخیره شد.'
          : 'حالت اجرای سرور روی DRY_RUN (دفتر کل کاغذی ایمن) ذخیره شد.'
      );
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'خطا در تغییر حالت اجرای سرور');
    } finally {
      setBusyAction(false);
    }
  };

  const handleSaveKalshiCredentials = async () => {
    if (!apiKeyIdDraft.trim() || !privateKeyDraft.trim()) {
      setErrorMsg('لطفاً هم API Key ID و هم کلید خصوصی RSA/Ed25519 کالشی را وارد کنید.');
      return;
    }
    setBusyAction(true);
    setErrorMsg(null);
    setFeedbackMsg(null);
    try {
      const res = await api.saveKalshiConfig({
        api_key_id: apiKeyIdDraft.trim(),
        private_key_pem: privateKeyDraft.trim(),
        env: kalshiEnvDraft,
        test_connection: true,
      });
      setKalshiStatus(res.status);
      setApiKeyIdDraft('');
      setPrivateKeyDraft('');
      setFeedbackMsg(res.message);
      await fetchPlaybook({ forceRefresh: true });
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'خطا در اتصال کلید Kalshi API');
    } finally {
      setBusyAction(false);
    }
  };

  const handleSwitchBlockMode = async (nextMode: PerpBlockMode) => {
    if (nextMode === blockMode || busyAction) return;
    setBlockMode(nextMode);
    setBusyAction(true);
    setErrorMsg(null);
    setFeedbackMsg(null);
    try {
      const parsedBudget = Number(budgetInput);
      const res = await api.savePerpConfig({
        profile_id: profileId,
        target_date: snapshot?.selected_date || targetDate || undefined,
        perp_block_mode: nextMode,
        perp_zigzag_mode: zigzagMode,
        perp_base_budget_usd: Number.isFinite(parsedBudget) && parsedBudget >= 1 ? parsedBudget : undefined,
      });
      setSnapshot(res.snapshot);
      setFeedbackMsg(
        nextMode === 'TWO_WAY_FLIP'
          ? 'مد دوطرفه بلوکی (Flip 2+3) فعال و ذخیره شد.'
          : 'مد تک‌جهته (صبر نقد در پولبک · 0x → maj_dir) فعال و ذخیره شد.'
      );
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'خطا در ذخیره مد پلی‌بوک');
    } finally {
      setBusyAction(false);
    }
  };

  const handleSwitchZigzagMode = async (nextZigzagMode: PerpZigzagMode) => {
    if (nextZigzagMode === zigzagMode || busyAction) return;
    setZigzagMode(nextZigzagMode);
    setBusyAction(true);
    setErrorMsg(null);
    setFeedbackMsg(null);
    try {
      const parsedBudget = Number(budgetInput);
      const res = await api.savePerpConfig({
        profile_id: profileId,
        target_date: snapshot?.selected_date || targetDate || undefined,
        perp_block_mode: blockMode,
        perp_zigzag_mode: nextZigzagMode,
        perp_base_budget_usd: Number.isFinite(parsedBudget) && parsedBudget >= 1 ? parsedBudget : undefined,
      });
      setSnapshot(res.snapshot);
      setFeedbackMsg(
        nextZigzagMode === 'WEEKLY_TREND_OPEN'
          ? 'مد دسته ۳ (زیگزاگ روزانه ← ورود واحد با ترند هفتگی از اوپن هفته · ۳/۳=۲.۰x ، ۲/۳=۱.۰x) فعال و ذخیره شد.'
          : 'مد دسته ۳ روی عدم معامله انتخابی (NO_TRADE · 0.0x) ذخیره شد.'
      );
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'خطا در ذخیره مد دسته ۳ پلی‌بوک');
    } finally {
      setBusyAction(false);
    }
  };

  const handleSaveBudget = async () => {
    const parsed = Number(budgetInput);
    if (!Number.isFinite(parsed) || parsed < 1) {
      setErrorMsg('بودجه پایه مارجین باید حداقل ۱ دلار باشد.');
      return;
    }
    setBusyAction(true);
    setErrorMsg(null);
    setFeedbackMsg(null);
    try {
      const res = await api.savePerpConfig({
        profile_id: profileId,
        target_date: snapshot?.selected_date || targetDate || undefined,
        perp_base_budget_usd: parsed,
      });
      setSnapshot(res.snapshot);
      setBudgetInput(String(res.snapshot.base_budget_usd));
      setFeedbackMsg(`بودجه پایه مارجین KXAMZNPERP روی $${res.snapshot.base_budget_usd.toFixed(2)} ذخیره شد.`);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'خطا در ذخیره بودجه پایه مارجین');
    } finally {
      setBusyAction(false);
    }
  };

  const handleSelectDay = (dayDate: string) => {
    if (onChangeTargetDate) {
      onChangeTargetDate(dayDate);
    } else {
      fetchPlaybook({ dateOverride: dayDate, modeOverride: blockMode, zigzagOverride: zigzagMode });
    }
  };

  const handleExecuteDeltaRebalance = async () => {
    if (!snapshot?.has_dataset) return;
    if (uiExecMode === 'LIVE' && !confirmLive) {
      setErrorMsg('برای ارسال سفارش واقعی (LIVE) روی KXAMZNPERP، ابتدا تیک تایید ایمنی را فعال کنید.');
      return;
    }
    const parsedBudget = Number(budgetInput);
    const effBudget =
      Number.isFinite(parsedBudget) && parsedBudget >= 1 ? parsedBudget : snapshot.base_budget_usd;

    setBusyAction(true);
    setErrorMsg(null);
    setFeedbackMsg(null);
    try {
      const res = await api.executePerpRebalance({
        profile_id: profileId,
        target_date: snapshot.selected_date || targetDate || undefined,
        mode: uiExecMode,
        confirm_live: uiExecMode === 'LIVE' ? confirmLive : false,
        block_mode: blockMode,
        zigzag_mode: zigzagMode,
        base_budget_usd: effBudget,
        preserve_aligned_hold: true,
      });
      setSnapshot(res.snapshot);
      setFeedbackMsg(res.message_fa);
      if (uiExecMode === 'LIVE') {
        setConfirmLive(false);
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'خطا در اجرای تطبیق پوزیشن KXAMZNPERP');
    } finally {
      setBusyAction(false);
    }
  };

  const handleResetPaperLedger = async () => {
    setBusyAction(true);
    setErrorMsg(null);
    setFeedbackMsg(null);
    try {
      const parsedBudget = Number(budgetInput);
      const res = await api.resetPerpPaperLedger({
        profile_id: profileId,
        target_date: snapshot?.selected_date || targetDate || undefined,
        base_budget_usd: Number.isFinite(parsedBudget) && parsedBudget >= 1 ? parsedBudget : undefined,
      });
      setSnapshot(res.snapshot);
      setFeedbackMsg(res.message_fa);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'خطا در ریست دفتر کل کاغذی');
    } finally {
      setBusyAction(false);
    }
  };

  const pb = snapshot?.playbook;
  const quote = snapshot?.quote;
  const ledger = snapshot?.paper_ledger;
  const liveAcct = snapshot?.live_account;
  const delta = snapshot?.delta_preview;
  const activeDay = pb?.active_day_plan;
  const weeklySig = snapshot?.weekly_tie_signal;
  const weeklyTrendDir = pb?.weekly_trend_dir || weeklySig?.predicted_dir || pb?.weekly_tie_dir || 'UP';
  const weeklyVoteLabel = pb?.weekly_vote_ratio_label || weeklySig?.vote_ratio_label || '3/3';
  const weeklyWinRate =
    pb?.weekly_win_rate_pct !== undefined && pb?.weekly_win_rate_pct !== null
      ? pb.weekly_win_rate_pct
      : weeklySig?.win_rate_pct ?? null;
  const weekOpenP0 =
    snapshot?.week_open_p0 !== undefined && snapshot?.week_open_p0 !== null
      ? snapshot.week_open_p0
      : pb?.week_open_p0 ?? null;
  const weekOpenContractP0 =
    snapshot?.week_open_contract_p0 !== undefined && snapshot?.week_open_contract_p0 !== null
      ? snapshot.week_open_contract_p0
      : pb?.week_open_contract_p0 ?? null;

  const summaryPills = pb ? (
    <>
      <span
        dir="ltr"
        data-testid="perp-pattern-code-pill"
        className="rounded bg-slate-950 text-orange-300 border border-orange-500/60 px-2 py-0.5 font-mono font-extrabold tracking-wider"
      >
        {pb.pattern_code || '—'}
      </span>
      <span
        data-testid="perp-category-pill"
        className={`rounded border px-2 py-0.5 font-extrabold ${categoryBadgeClasses(
          pb.category,
          pb.zigzag_mode || zigzagMode
        )}`}
      >
        {pb.category}
      </span>
      <span
        dir="ltr"
        className="rounded bg-emerald-50 border border-emerald-300 text-emerald-950 px-2 py-0.5 font-mono font-extrabold"
      >
        SL: NONE · Max {pb.max_safe_leverage.toFixed(1)}x
      </span>
      {quote && quote.share_price_usd > 0 && (
        <span
          dir="ltr"
          data-testid="perp-live-price-pill"
          className="rounded bg-orange-50 border border-orange-300 text-orange-950 px-2 py-0.5 font-mono font-extrabold"
        >
          AMZN ${quote.share_price_usd.toFixed(2)} (Perp ${quote.contract_mark_price.toFixed(4)})
        </span>
      )}
    </>
  ) : null;

  return (
    <CollapsibleBox
      storageKey="tab2_kxamznperp_32_playbook"
      defaultExpanded={true}
      title="پلی‌بوک ۳۲ پترن ثابت هفتگی KXAMZNPERP (بدون استاپ‌لاس · ضدلیکوییدیشن سقف ۲.۵x)"
      icon={<Shield className="h-4 w-4 text-orange-600" />}
      summaryPills={summaryPills}
      headerRight={
        <div className="flex items-center gap-2 flex-wrap">
          <button
            type="button"
            data-testid="perp-autopilot-master-pill"
            disabled={busyAction}
            onClick={(e) => {
              e.stopPropagation();
              handleToggleAutopilotEnabled();
            }}
            className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 text-[11px] font-extrabold transition ${
              autopilotEnabled
                ? 'border-emerald-400 bg-emerald-600 text-white'
                : 'border-slate-300 bg-slate-100 text-slate-700 hover:bg-slate-200'
            }`}
            title="روشن/خاموش زمان‌بند خودکار پس‌زمینه KXAMZNPERP (همگام با تب ۵)"
          >
            <Power className="h-3 w-3" />
            <span>اتوپایلوت: {autopilotEnabled ? `روشن (${uiExecMode})` : 'خاموش'}</span>
          </button>
          <button
            type="button"
            data-testid="perp-kalshi-key-btn"
            onClick={(e) => {
              e.stopPropagation();
              setShowKalshiAuthBox((v) => !v);
            }}
            className={`inline-flex items-center gap-1 rounded border px-2 py-0.5 text-[11px] font-bold ${
              kalshiStatus?.connected || liveAcct?.connected
                ? 'border-emerald-300 bg-emerald-50 text-emerald-900'
                : 'border-slate-300 bg-white text-slate-700 hover:bg-slate-50'
            }`}
          >
            <KeyRound className="h-3 w-3" />
            <span>{kalshiStatus?.connected || liveAcct?.connected ? 'Kalshi متصل ✓' : 'کلید Kalshi API'}</span>
          </button>
          <a
            href={quote?.kalshi_url || 'https://kalshi.com/perps/kxamznperp'}
            target="_blank"
            rel="noreferrer"
            onClick={(e) => e.stopPropagation()}
            className="inline-flex items-center gap-1 rounded border border-orange-300 bg-orange-50 hover:bg-orange-100 px-2 py-0.5 text-[11px] font-mono font-bold text-orange-950"
          >
            <span>KXAMZNPERP</span>
            <ExternalLink className="h-3 w-3" />
          </a>
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              fetchPlaybook({ forceRefresh: true });
            }}
            disabled={loading || busyAction}
            className="inline-flex items-center gap-1 rounded border border-slate-300 bg-white hover:bg-slate-50 px-2 py-0.5 text-[11px] font-bold text-slate-700 disabled:opacity-50"
          >
            <RefreshCw className={`h-3 w-3 ${loading ? 'animate-spin' : ''}`} />
            <span>بروزرسانی مظنه</span>
          </button>
        </div>
      }
      bodyClassName="p-3.5 border-t border-orange-200 bg-gradient-to-b from-orange-50/40 via-white to-slate-50/50"
    >
      <div data-testid="kxamznperp-playbook-panel" className="flex flex-col gap-3 text-xs">
        {showKalshiAuthBox && (
          <div
            data-testid="perp-kalshi-auth-drawer"
            className="rounded-xl border border-indigo-300 bg-indigo-50/60 p-3 flex flex-col gap-2"
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-extrabold text-indigo-950 flex items-center gap-1.5">
                <KeyRound className="h-3.5 w-3.5 text-indigo-700" />
                <span>اتصال حساب رسمی Kalshi Trade / Margin API v2 (ایزوله با پیشوند afp روی KXAMZNPERP)</span>
              </span>
              <span className="font-mono text-[11px] font-bold text-slate-700" dir="ltr">
                {kalshiStatus?.connected
                  ? `CONNECTED · ${kalshiStatus.env.toUpperCase()} (${kalshiStatus.masked_key_id || kalshiStatus.key_type})`
                  : 'NOT CONNECTED (DRY_RUN Active)'}
              </span>
            </div>
            <div className="grid grid-cols-1 md:grid-cols-12 gap-2 items-start">
              <select
                value={kalshiEnvDraft}
                onChange={(e) => setKalshiEnvDraft(e.target.value as 'prod' | 'demo')}
                className="md:col-span-2 h-8 rounded-md border border-slate-300 bg-white px-2 font-mono text-xs font-bold"
                dir="ltr"
              >
                <option value="prod">PROD (Live)</option>
                <option value="demo">DEMO</option>
              </select>
              <input
                type="text"
                dir="ltr"
                value={apiKeyIdDraft}
                onChange={(e) => setApiKeyIdDraft(e.target.value)}
                placeholder="Kalshi API Key ID"
                className="md:col-span-4 h-8 rounded-md border border-slate-300 bg-white px-2.5 font-mono text-xs"
              />
              <textarea
                dir="ltr"
                rows={1}
                value={privateKeyDraft}
                onChange={(e) => setPrivateKeyDraft(e.target.value)}
                placeholder="-----BEGIN RSA PRIVATE KEY----- ..."
                className="md:col-span-4 min-h-[32px] rounded-md border border-slate-300 bg-white px-2.5 py-1.5 font-mono text-[11px]"
              />
              <button
                type="button"
                disabled={busyAction}
                onClick={handleSaveKalshiCredentials}
                className="md:col-span-2 h-8 rounded-md bg-indigo-700 hover:bg-indigo-800 text-white text-xs font-extrabold disabled:opacity-50"
              >
                ذخیره و تست کلید
              </button>
            </div>
          </div>
        )}

        {/* Top Controls Row: Quote + Category 2/3 Mode Switches + Base Margin Budget + Safe DRY-RUN / LIVE Toggle */}
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-2.5 items-stretch">
          {/* 1. Live KXAMZNPERP Quote Box */}
          <div className="lg:col-span-4 rounded-xl border border-orange-200 bg-white p-3 shadow-2xs flex flex-col justify-between gap-1.5">
            <div className="flex items-center justify-between gap-2">
              <span className="font-extrabold text-slate-800 flex items-center gap-1.5">
                <Activity className="h-3.5 w-3.5 text-orange-600" />
                <span>مظنه قرارداد دائمی کالشی (KXAMZNPERP)</span>
              </span>
              <span
                dir="ltr"
                className={`px-2 py-0.5 rounded-full text-[10px] font-mono font-extrabold border ${
                  quote?.is_open
                    ? 'bg-emerald-100 text-emerald-900 border-emerald-300'
                    : 'bg-amber-50 text-amber-900 border-amber-300'
                }`}
              >
                {quote?.is_open ? 'OPEN · LIVE' : quote?.price_source || 'FALLBACK'}
              </span>
            </div>

            <div className="flex items-baseline justify-between gap-2 pt-0.5">
              <div>
                <div className="text-[11px] text-slate-500">قیمت پایه سهم AMZN:</div>
                <div
                  dir="ltr"
                  data-testid="perp-share-price-usd"
                  className="font-mono text-lg font-black text-slate-950"
                >
                  {quote && quote.share_price_usd > 0 ? `$${quote.share_price_usd.toFixed(2)}` : '—'}
                </div>
              </div>
              <div className="text-left" dir="ltr">
                <div className="text-[10px] text-slate-500">
                  1 Contract = {quote?.contract_size ?? 0.02} AMZN
                </div>
                <div className="font-mono text-sm font-extrabold text-orange-700">
                  {quote && quote.contract_mark_price > 0
                    ? `$${quote.contract_mark_price.toFixed(4)} / ctr`
                    : '—'}
                </div>
              </div>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-1.5 pt-1 border-t border-slate-100 text-[11px] text-slate-600">
              <span dir="ltr" className="font-mono">
                Bid: {quote?.best_bid_contract ? `$${quote.best_bid_contract.toFixed(4)}` : '—'} | Ask:{' '}
                {quote?.best_ask_contract ? `$${quote.best_ask_contract.toFixed(4)}` : '—'}
              </span>
              <span dir="ltr" className="font-mono text-[10px] text-slate-500">
                MinStep {quote?.minimum_quantity ?? 0.01} · Maker 0.02%
              </span>
            </div>
          </div>

          {/* 2. Category 2 Block Mode Switch + Category 3 Zigzag Weekly-Open Switch + Week Selector */}
          <div className="lg:col-span-5 rounded-xl border border-slate-200 bg-white p-3 shadow-2xs flex flex-col justify-between gap-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-extrabold text-slate-800 flex items-center gap-1.5">
                <ArrowLeftRight className="h-3.5 w-3.5 text-indigo-600" />
                <span>مد اجرایی دسته ۲ (بلوکی ۳-۲) و دسته ۳ (زیگزاگ):</span>
              </span>
              {snapshot && snapshot.available_weeks.length > 0 && (
                <select
                  aria-label="انتخاب هفته معاملاتی پلی‌بوک"
                  data-testid="perp-week-select"
                  value={snapshot.week_monday || ''}
                  onChange={(e) => {
                    const wk = snapshot.available_weeks.find((w) => w.week_monday === e.target.value);
                    if (wk) handleSelectDay(wk.first_date);
                  }}
                  className="h-7 rounded-md border border-slate-300 bg-slate-50 px-2 font-mono text-[11px] font-bold text-slate-800"
                  dir="ltr"
                >
                  {snapshot.available_weeks.map((w) => (
                    <option key={w.week_monday} value={w.week_monday}>
                      {w.first_date} .. {w.last_date} ({w.status})
                    </option>
                  ))}
                </select>
              )}
            </div>

            <div className="grid grid-cols-2 gap-1.5">
              <button
                type="button"
                data-testid="perp-mode-two-way-flip"
                disabled={busyAction}
                onClick={() => handleSwitchBlockMode('TWO_WAY_FLIP')}
                className={`rounded-lg border px-2.5 py-1.5 text-right transition ${
                  blockMode === 'TWO_WAY_FLIP'
                    ? 'bg-orange-600 text-white border-orange-700 font-extrabold shadow-2xs'
                    : 'bg-slate-50 hover:bg-slate-100 text-slate-700 border-slate-300 font-bold'
                }`}
              >
                <div className="text-[11px]">دسته ۲: دوطرفه بلوکی (Flip 2+3)</div>
                <div
                  className={`text-[10px] mt-0.5 ${
                    blockMode === 'TWO_WAY_FLIP' ? 'text-orange-100' : 'text-slate-500'
                  }`}
                >
                  پیش‌فرض · بلوک مخالف ≥۲روزه 1.5x ➔ موج اصلی 2.5x
                </div>
              </button>

              <button
                type="button"
                data-testid="perp-mode-one-way-wait"
                disabled={busyAction}
                onClick={() => handleSwitchBlockMode('ONE_WAY_WAIT')}
                className={`rounded-lg border px-2.5 py-1.5 text-right transition ${
                  blockMode === 'ONE_WAY_WAIT'
                    ? 'bg-indigo-700 text-white border-indigo-800 font-extrabold shadow-2xs'
                    : 'bg-slate-50 hover:bg-slate-100 text-slate-700 border-slate-300 font-bold'
                }`}
              >
                <div className="text-[11px]">دسته ۲: تک‌جهته (صبر در پولبک)</div>
                <div
                  className={`text-[10px] mt-0.5 ${
                    blockMode === 'ONE_WAY_WAIT' ? 'text-indigo-100' : 'text-slate-500'
                  }`}
                >
                  روزهای مخالف 0.0x نقد ➔ ورود روی موج اصلی
                </div>
              </button>
            </div>

            {/* Category 3 Switch: WEEKLY_TREND_OPEN (default active) vs NO_TRADE (optional) */}
            <div className="flex flex-wrap items-center justify-between gap-1.5 pt-1.5 border-t border-slate-100">
              <span className="text-[10.5px] font-extrabold text-slate-700">
                دسته ۳ (زیگزاگ روزانه ← ورود واحد با ترند هفتگی از اوپن هفته · ۳/۳=۲.۰x ، ۲/۳=۱.۰x):
              </span>
              <div className="inline-flex rounded-lg border border-slate-300 p-0.5 bg-slate-100">
                <button
                  type="button"
                  data-testid="perp-zigzag-mode-weekly-open"
                  disabled={busyAction}
                  onClick={() => handleSwitchZigzagMode('WEEKLY_TREND_OPEN')}
                  className={`px-2 py-0.5 rounded-md text-[10.5px] font-extrabold transition ${
                    zigzagMode === 'WEEKLY_TREND_OPEN'
                      ? 'bg-indigo-700 text-white shadow-2xs'
                      : 'text-slate-600 hover:text-slate-900'
                  }`}
                >
                  ترند هفتگی از اوپن (پیش‌فرض)
                </button>
                <button
                  type="button"
                  data-testid="perp-zigzag-mode-no-trade"
                  disabled={busyAction}
                  onClick={() => handleSwitchZigzagMode('NO_TRADE')}
                  className={`px-2 py-0.5 rounded-md text-[10.5px] font-extrabold transition ${
                    zigzagMode === 'NO_TRADE'
                      ? 'bg-slate-700 text-white shadow-2xs'
                      : 'text-slate-600 hover:text-slate-900'
                  }`}
                >
                  عدم معامله (0.0x)
                </button>
              </div>
            </div>
          </div>

          {/* 3. Base Margin Budget + Safe DRY-RUN / LIVE Execution Mode Switch */}
          <div className="lg:col-span-3 rounded-xl border border-slate-200 bg-white p-3 shadow-2xs flex flex-col justify-between gap-2">
            <div>
              <label className="block text-[11px] font-extrabold text-slate-700 mb-1">
                بودجه پایه مارجین دلاری (1.0x Base):
              </label>
              <div className="flex items-center gap-1.5">
                <div className="relative flex-1">
                  <DollarSign className="h-3.5 w-3.5 text-slate-400 absolute left-2 top-1/2 -translate-y-1/2" />
                  <input
                    type="number"
                    min={1}
                    max={100000}
                    step={10}
                    dir="ltr"
                    data-testid="perp-base-budget-input"
                    value={budgetInput}
                    onChange={(e) => setBudgetInput(e.target.value)}
                    className="w-full h-8 rounded-md border border-slate-300 pl-6 pr-2 font-mono text-xs font-extrabold text-slate-900 focus:border-orange-500 focus:outline-none"
                  />
                </div>
                <button
                  type="button"
                  data-testid="perp-save-budget-btn"
                  disabled={busyAction}
                  onClick={handleSaveBudget}
                  className="h-8 px-2.5 rounded-md bg-slate-900 hover:bg-slate-800 text-white text-[11px] font-extrabold disabled:opacity-50"
                >
                  ذخیره
                </button>
              </div>
            </div>

            <div className="flex items-center justify-between gap-1.5 pt-1 border-t border-slate-100">
              <span className="text-[11px] font-bold text-slate-600">حالت اجرای سرور:</span>
              <div className="inline-flex rounded-lg border border-slate-300 p-0.5 bg-slate-100">
                <button
                  type="button"
                  data-testid="perp-exec-mode-dry-run"
                  disabled={busyAction}
                  onClick={() => handleSwitchExecMode('DRY_RUN')}
                  className={`px-2.5 py-1 rounded-md font-mono text-[11px] font-extrabold transition ${
                    uiExecMode === 'DRY_RUN'
                      ? 'bg-emerald-600 text-white shadow-2xs'
                      : 'text-slate-600 hover:text-slate-900'
                  }`}
                >
                  DRY-RUN
                </button>
                <button
                  type="button"
                  data-testid="perp-exec-mode-live"
                  disabled={busyAction}
                  onClick={() => handleSwitchExecMode('LIVE')}
                  className={`px-2.5 py-1 rounded-md font-mono text-[11px] font-extrabold transition ${
                    uiExecMode === 'LIVE'
                      ? 'bg-rose-600 text-white shadow-2xs'
                      : 'text-slate-600 hover:text-slate-900'
                  }`}
                >
                  LIVE
                </button>
              </div>
            </div>
          </div>
        </div>

        {/* Empty Dataset Notice */}
        {snapshot && !snapshot.has_dataset && (
          <div className="rounded-xl border border-amber-300 bg-amber-50 p-3 text-amber-950 font-bold">
            برای استخراج خودکار پترن ۵روزه هفته و برنامه اهرم روزبه‌روز KXAMZNPERP، ابتدا فایل اکسل ۹۴ ستونی آمازون (.xlsx) را بارگذاری نمایید.
          </div>
        )}

        {/* Active Week Pattern Header Banner */}
        {snapshot?.has_dataset && pb && (
          <>
            <div
              data-testid="perp-pattern-summary-banner"
              className="rounded-xl border border-slate-800 bg-gradient-to-l from-[#131921] via-[#232F3E] to-slate-900 text-white p-3.5 shadow-xs flex flex-wrap items-center justify-between gap-3"
            >
              <div className="flex flex-wrap items-center gap-2.5">
                <div className="flex flex-col">
                  <span className="text-[10px] text-orange-300 font-bold">کد پترن هفته انتخابی</span>
                  <div className="flex items-center gap-1.5 mt-0.5">
                    <span
                      dir="ltr"
                      data-testid="perp-detected-pattern-code"
                      className="font-mono text-lg font-black tracking-widest text-orange-300 bg-white/10 px-2.5 py-0.5 rounded-lg border border-orange-400/50"
                    >
                      {pb.pattern_code}
                    </span>
                    <span
                      dir="ltr"
                      className="font-mono text-xs font-bold text-slate-300 bg-white/5 px-2 py-0.5 rounded border border-white/15"
                      title="A = هم‌جهت با اکثریت هفته · C = مخالف اکثریت هفته"
                    >
                      {pb.shape_code} ({pb.a_count}A/{pb.c_count}C)
                    </span>
                  </div>
                </div>

                <div className="h-8 w-px bg-white/15 hidden sm:block" />

                <div className="flex flex-col gap-1">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span
                      data-testid="perp-detected-category-badge"
                      className={`px-2.5 py-0.5 rounded-md border text-[11px] font-extrabold ${categoryBadgeClasses(
                        pb.category,
                        pb.zigzag_mode || zigzagMode
                      )}`}
                    >
                      {pb.category_label_fa}
                    </span>
                    <span
                      dir="ltr"
                      className={`px-2 py-0.5 rounded font-mono text-[11px] font-extrabold ${
                        pb.maj_dir === 'UP'
                          ? 'bg-emerald-500/20 text-emerald-300 border border-emerald-400/50'
                          : 'bg-rose-500/20 text-rose-300 border border-rose-400/50'
                      }`}
                    >
                      maj_dir: {pb.maj_dir} ({pb.up_days_count}U / {pb.down_days_count}D)
                    </span>
                    <span
                      data-testid="perp-weekly-trend-badge"
                      className={`px-2 py-0.5 rounded border text-[11px] font-extrabold ${
                        weeklyTrendDir === 'UP'
                          ? 'bg-indigo-500/25 border-indigo-300/60 text-indigo-100'
                          : 'bg-purple-500/25 border-purple-300/60 text-purple-100'
                      }`}
                    >
                      ترند هفتگی: {weeklyTrendDir === 'UP' ? 'UP (لانگ)' : 'DOWN (شورت)'} · توافق{' '}
                      <b className="font-mono" dir="ltr">
                        {weeklyVoteLabel}
                      </b>
                      {weeklyWinRate !== null ? ` (${weeklyWinRate.toFixed(1)}%)` : ''}
                    </span>
                    {weekOpenP0 !== null && weekOpenP0 > 0 && (
                      <span
                        dir="ltr"
                        data-testid="perp-week-open-p0-badge"
                        className="px-2 py-0.5 rounded bg-amber-500/20 border border-amber-300/50 text-amber-200 font-mono text-[11px] font-extrabold"
                      >
                        P₀ Open: ${weekOpenP0.toFixed(2)}
                        {weekOpenContractP0 !== null && weekOpenContractP0 > 0
                          ? ` (Ctr $${weekOpenContractP0.toFixed(4)})`
                          : ''}
                      </span>
                    )}
                    {pb.tie_broken_by_weekly && (
                      <span className="px-2 py-0.5 rounded bg-indigo-500/25 border border-indigo-300/40 text-indigo-200 text-[10px] font-bold">
                        گره‌گشایی تساوی ۲-۲ با سیگنال هفتگی ({pb.weekly_tie_dir})
                      </span>
                    )}
                  </div>
                  <div className="text-xs text-slate-200 font-bold">{pb.command_label_fa}</div>
                </div>
              </div>

              <div className="flex flex-col items-end gap-1 text-[11px]">
                <span className="inline-flex items-center gap-1 rounded-full bg-emerald-500/20 border border-emerald-400/50 px-2.5 py-0.5 font-extrabold text-emerald-200">
                  <Shield className="h-3.5 w-3.5" />
                  <span>استاپ‌لاس: صفر (ضدلیکوییدیشن با سقف سخت ≤ ۲.۵x در برابر ۴.۹x کالشی)</span>
                </span>
                <span className="text-[10px] text-slate-300 font-bold">
                  قانون دسته ۳: زیگزاگ روزانه ← ورود واحد با ترند هفتگی از اوپن هفته (۳/۳=۲.۰x ، ۲/۳=۱.۰x)
                </span>
                {snapshot.holiday_skipped_dates.length > 0 && (
                  <span className="text-[10px] text-amber-300 font-mono">
                    تعطیلی کامل بازار بورس آمریکا (حذف از پترن هفته):{' '}
                    {snapshot.holiday_skipped_dates.join(', ')}
                  </span>
                )}
              </div>
            </div>

            {/* 5-Day (or 4-Day Holiday) Monday..Friday Signal & Leverage Schedule Strip */}
            <div
              data-testid="perp-5day-schedule-grid"
              className={`grid grid-cols-1 sm:grid-cols-2 ${
                pb.days.length === 4 ? 'lg:grid-cols-4' : 'lg:grid-cols-5'
              } gap-2.5`}
            >
              {pb.days.map((d) => {
                const isSelected = Boolean(d.is_selected_day);
                const isUp = d.predicted_dir === 'UP';
                return (
                  <button
                    key={d.date}
                    type="button"
                    data-testid={`perp-day-card-${d.date}`}
                    onClick={() => handleSelectDay(d.date)}
                    className={`text-right rounded-xl border p-3 transition flex flex-col justify-between gap-2 ${
                      isSelected
                        ? 'border-orange-500 ring-2 ring-orange-400/40 bg-orange-50/70 shadow-sm'
                        : 'border-slate-200 bg-white hover:border-orange-300 hover:bg-orange-50/20'
                    }`}
                  >
                    <div className="flex items-center justify-between gap-1">
                      <div>
                        <div className="font-extrabold text-slate-900 text-xs">
                          {d.weekday_fa}{' '}
                          {isSelected && <span className="text-orange-600 font-black">★</span>}
                        </div>
                        <div dir="ltr" className="font-mono text-[11px] text-slate-500">
                          {d.date}
                        </div>
                      </div>
                      <span
                        dir="ltr"
                        className={`px-2 py-0.5 rounded font-mono text-[10px] font-extrabold border ${
                          d.shape_role === 'A'
                            ? 'bg-sky-50 text-sky-900 border-sky-300'
                            : 'bg-amber-50 text-amber-900 border-amber-300'
                        }`}
                      >
                        {d.shape_role === 'A' ? 'A · هم‌جهت' : `C · بلوک ${d.contiguous_block_len}`}
                      </span>
                    </div>

                    {/* Daily ens_ref3_aligned Signal */}
                    <div className="flex items-center justify-between gap-1.5 py-1.5 px-2 rounded-lg bg-slate-50 border border-slate-200/80">
                      <span
                        dir="ltr"
                        className={`inline-flex items-center gap-1 font-mono font-black text-xs ${
                          isUp ? 'text-emerald-700' : 'text-rose-600'
                        }`}
                      >
                        {isUp ? (
                          <TrendingUp className="h-3.5 w-3.5" />
                        ) : (
                          <TrendingDown className="h-3.5 w-3.5" />
                        )}
                        <span>{d.predicted_dir}</span>
                      </span>
                      <span
                        dir="ltr"
                        className="font-mono text-[11px] font-extrabold text-indigo-900 bg-indigo-50 border border-indigo-200 px-1.5 py-0.2 rounded"
                      >
                        {d.vote_ratio_label}
                      </span>
                      <span dir="ltr" className="font-mono text-[11px] font-bold text-slate-700">
                        {d.win_rate_pct.toFixed(1)}%
                      </span>
                    </div>

                    {/* Day Target Leverage & Target Contracts */}
                    <div className="flex flex-col gap-1 pt-0.5">
                      <div className="flex items-center justify-between gap-1">
                        <span className="text-[11px] text-slate-500 font-bold">اهرم هدف روز:</span>
                        <span
                          dir="ltr"
                          data-testid={`perp-day-leverage-${d.date}`}
                          className={`px-2 py-0.5 rounded-md border font-mono text-xs font-black ${positionBadgeClasses(
                            d.target_sign
                          )}`}
                        >
                          {d.target_sign === 0
                            ? '0.0x FLAT'
                            : `${d.signed_leverage > 0 ? '+' : ''}${d.signed_leverage.toFixed(1)}x ${
                                d.target_position
                              }`}
                        </span>
                      </div>

                      <div className="flex items-center justify-between text-[10px] text-slate-600 font-mono" dir="ltr">
                        <span>Target Ctrs:</span>
                        <span className="font-extrabold text-slate-900">
                          {formatSignedContracts(d.target_contracts ?? 0)} ($
                          {(d.target_notional_usd ?? 0).toFixed(2)})
                        </span>
                      </div>
                      <div className="text-[10px] text-slate-500 leading-snug line-clamp-2">
                        {d.note_fa}
                      </div>
                    </div>
                  </button>
                );
              })}
            </div>

            {/* Simple Delta Rebalance Execution Bar + Paper / Live Position Ledger */}
            <div className="grid grid-cols-1 lg:grid-cols-12 gap-3 pt-1">
              {/* Left / Main: Simple Delta Rebalance Formula & Execute Button */}
              <div className="lg:col-span-6 rounded-xl border border-slate-200 bg-white p-3.5 shadow-2xs flex flex-col justify-between gap-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="font-extrabold text-slate-900 flex items-center gap-1.5">
                    <Layers className="h-4 w-4 text-orange-600" />
                    <span>
                      تطبیق خطی پوزیشن روز انتخابی ({activeDay?.weekday_fa} {activeDay?.date})
                    </span>
                  </div>
                  <span
                    dir="ltr"
                    className="rounded bg-slate-100 border border-slate-300 px-2 py-0.5 font-mono text-[10px] font-bold text-slate-700"
                  >
                    delta = target_contracts - current_contracts
                  </span>
                </div>

                {delta && (
                  <div className="grid grid-cols-3 gap-2 rounded-lg bg-slate-50 border border-slate-200 p-2.5 text-center font-mono">
                    <div>
                      <div className="text-[10px] font-sans text-slate-500">پوزیشن فعلی</div>
                      <div
                        dir="ltr"
                        data-testid="perp-delta-current-contracts"
                        className="text-sm font-black text-slate-800"
                      >
                        {formatSignedContracts(delta.current_contracts)}
                      </div>
                    </div>
                    <div>
                      <div className="text-[10px] font-sans text-slate-500">
                        پوزیشن هدف ({activeDay ? `${activeDay.target_leverage.toFixed(1)}x` : '0x'})
                      </div>
                      <div
                        dir="ltr"
                        data-testid="perp-delta-target-contracts"
                        className="text-sm font-black text-indigo-800"
                      >
                        {formatSignedContracts(delta.target_contracts)}
                      </div>
                    </div>
                    <div>
                      <div className="text-[10px] font-sans text-slate-500">تفاضل خالص (Delta)</div>
                      <div
                        dir="ltr"
                        data-testid="perp-delta-value"
                        className={`text-sm font-black ${
                          delta.delta_contracts > 0
                            ? 'text-emerald-700'
                            : delta.delta_contracts < 0
                            ? 'text-rose-600'
                            : 'text-slate-600'
                        }`}
                      >
                        {delta.should_trade
                          ? `${delta.order_side?.toUpperCase()} ${delta.order_count_str}`
                          : 'HOLD (0.00)'}
                      </div>
                    </div>
                  </div>
                )}

                {uiExecMode === 'LIVE' && (
                  <label className="flex items-start gap-2 rounded-lg border border-rose-300 bg-rose-50 p-2.5 text-[11px] text-rose-950 font-bold cursor-pointer">
                    <input
                      type="checkbox"
                      checked={confirmLive}
                      onChange={(e) => setConfirmLive(e.target.checked)}
                      className="mt-0.5 rounded border-rose-400 text-rose-600 focus:ring-rose-500"
                    />
                    <span>
                      تایید صریح ارسال سفارش واقعی (LIVE Maker-First · post_only=True) منحصراً روی تیکر{' '}
                      <b className="font-mono">KXAMZNPERP</b> با پیشوند ایزوله <b className="font-mono">afp-*</b>
                    </span>
                  </label>
                )}

                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    data-testid="perp-rebalance-btn"
                    disabled={busyAction || loading || (uiExecMode === 'LIVE' && !confirmLive)}
                    onClick={handleExecuteDeltaRebalance}
                    className={`flex-1 h-9 px-3.5 rounded-lg text-white text-xs font-extrabold flex items-center justify-center gap-1.5 shadow-xs transition disabled:opacity-50 ${
                      uiExecMode === 'LIVE'
                        ? 'bg-rose-600 hover:bg-rose-700'
                        : 'bg-gradient-to-r from-orange-600 to-amber-600 hover:from-orange-700 hover:to-amber-700'
                    }`}
                  >
                    <Play className="h-3.5 w-3.5" />
                    <span>
                      {uiExecMode === 'LIVE'
                        ? 'اجرای تطبیق پوزیشن واقعی (LIVE Maker-First)'
                        : 'تست تغییر پوزیشن کاغذی (Delta Rebalance · DRY-RUN)'}
                    </span>
                  </button>

                  {uiExecMode === 'DRY_RUN' && (
                    <button
                      type="button"
                      data-testid="perp-reset-paper-btn"
                      disabled={busyAction || loading}
                      onClick={handleResetPaperLedger}
                      className="h-9 px-3 rounded-lg border border-slate-300 bg-white hover:bg-slate-100 text-slate-700 text-xs font-bold inline-flex items-center gap-1 disabled:opacity-50"
                      title="صفر کردن پوزیشن کاغذی DRY-RUN بدون دست زدن به دیتابیس یا فرمول‌ها"
                    >
                      <RotateCcw className="h-3.5 w-3.5" />
                      <span>ریست کاغذی</span>
                    </button>
                  )}
                </div>
              </div>

              {/* Right: Persistent Paper Perp Position Ledger (`0.02%` Maker Fee) */}
              <div
                data-testid="perp-paper-ledger-card"
                className="lg:col-span-6 rounded-xl border border-slate-200 bg-white p-3.5 shadow-2xs flex flex-col justify-between gap-2.5"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="font-extrabold text-slate-900">
                    دفتر کل پوزیشن پرپ کاغذی (DRY_RUN · کارمزد Maker معادل 0.02%)
                  </span>
                  {ledger && (
                    <span
                      className={`px-2 py-0.5 rounded border text-[11px] font-extrabold ${positionBadgeClasses(
                        ledger.position_sign
                      )}`}
                    >
                      {ledger.position_label_fa}
                    </span>
                  )}
                </div>

                {ledger && (
                  <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-center">
                    <div className="rounded-lg bg-slate-50 border border-slate-200 p-2">
                      <div className="text-[10px] text-slate-500">قرارداد امضادار</div>
                      <div
                        dir="ltr"
                        data-testid="perp-ledger-contracts"
                        className="font-mono text-sm font-black text-slate-900"
                      >
                        {formatSignedContracts(ledger.current_contracts)}
                      </div>
                      <div dir="ltr" className="font-mono text-[10px] text-slate-500">
                        ({ledger.current_shares_equiv.toFixed(3)} AMZN)
                      </div>
                    </div>

                    <div className="rounded-lg bg-slate-50 border border-slate-200 p-2">
                      <div className="text-[10px] text-slate-500">میانگین ورود (سهم)</div>
                      <div dir="ltr" className="font-mono text-sm font-black text-slate-900">
                        {ledger.avg_entry_share_price > 0
                          ? `$${ledger.avg_entry_share_price.toFixed(2)}`
                          : '—'}
                      </div>
                      <div dir="ltr" className="font-mono text-[10px] text-slate-500">
                        اهرم فعلی: {ledger.current_leverage.toFixed(2)}x
                      </div>
                    </div>

                    <div className="rounded-lg bg-slate-50 border border-slate-200 p-2">
                      <div className="text-[10px] text-slate-500">سود/زیان لحظه‌ای</div>
                      <div
                        dir="ltr"
                        className={`font-mono text-sm font-black ${
                          ledger.unrealized_pnl_usd >= 0 ? 'text-emerald-700' : 'text-rose-600'
                        }`}
                      >
                        {formatSignedUsd(ledger.unrealized_pnl_usd)}
                      </div>
                      <div dir="ltr" className="font-mono text-[10px] text-slate-500">
                        ارزش: ${ledger.position_notional_usd.toFixed(2)}
                      </div>
                    </div>

                    <div className="rounded-lg bg-slate-50 border border-slate-200 p-2">
                      <div className="text-[10px] text-slate-500">سود/زیان تحقق‌یافته</div>
                      <div
                        dir="ltr"
                        data-testid="perp-ledger-realized-pnl"
                        className={`font-mono text-sm font-black ${
                          ledger.realized_pnl_usd >= 0 ? 'text-emerald-700' : 'text-rose-600'
                        }`}
                      >
                        {formatSignedUsd(ledger.realized_pnl_usd)}
                      </div>
                      <div dir="ltr" className="font-mono text-[10px] text-slate-500">
                        کارمزد: ${ledger.total_fees_usd.toFixed(4)}
                      </div>
                    </div>
                  </div>
                )}

                {ledger && ledger.history.length > 0 && (
                  <div className="text-[11px] text-slate-600 flex flex-wrap items-center justify-between gap-2 pt-1 border-t border-slate-100">
                    <span>
                      آخرین تطبیق: <b className="font-mono">{ledger.last_rebalance_date}</b> (پترن{' '}
                      <b className="font-mono">{ledger.last_pattern_code}</b> · {ledger.trades_count}{' '}
                      تراکنش کاغذی)
                    </span>
                    <span dir="ltr" className="font-mono text-[10px] text-slate-500">
                      {ledger.history[0]?.client_order_id}
                    </span>
                  </div>
                )}

                {/* Live KXAMZNPERP Margin Account Position Strip (Single Source of Truth) */}
                <div
                  data-testid="perp-live-account-strip"
                  className="rounded-lg border border-slate-200 bg-slate-50/90 px-2.5 py-1.5 text-[11px] flex flex-wrap items-center justify-between gap-2"
                >
                  <span className="font-extrabold text-slate-800">
                    پوزیشن زنده حساب کالشی (<span className="font-mono">KXAMZNPERP</span>):
                  </span>
                  {liveAcct?.connected && liveAcct.margin_enabled ? (
                    <div className="flex flex-wrap items-center gap-2 font-mono" dir="ltr">
                      <span className="font-black text-slate-950">
                        Ctrs: {formatSignedContracts(liveAcct.current_contracts)}
                      </span>
                      <span className="text-slate-400">|</span>
                      <span className="text-slate-700">
                        Eq: ${(liveAcct.account_equity_usd ?? 0).toFixed(2)}
                      </span>
                      <span className="text-slate-400">|</span>
                      <span
                        className={
                          liveAcct.unrealized_pnl_usd >= 0
                            ? 'text-emerald-700 font-bold'
                            : 'text-rose-600 font-bold'
                        }
                      >
                        uPnL: {formatSignedUsd(liveAcct.unrealized_pnl_usd)}
                      </span>
                      <span className="text-slate-400">|</span>
                      <span className="text-indigo-800 font-bold">
                        afp Resting: {liveAcct.resting_orders?.length ?? 0}
                      </span>
                    </div>
                  ) : (
                    <span className="text-slate-500 font-semibold">
                      {liveAcct?.connected
                        ? 'Margin غیرفعال یا در حال بررسی'
                        : 'کلید LIVE متصل نیست (اجرا روی دفتر کاغذی DRY_RUN)'}
                    </span>
                  )}
                </div>
              </div>
            </div>
          </>
        )}

        {/* Feedback / Error Toast Banner */}
        {feedbackMsg && (
          <div
            data-testid="perp-feedback-banner"
            className="rounded-lg border border-emerald-300 bg-emerald-50 px-3 py-2 text-xs text-emerald-950 font-bold flex items-center gap-2"
          >
            <CheckCircle2 className="h-4 w-4 text-emerald-700 shrink-0" />
            <span>{feedbackMsg}</span>
          </div>
        )}
        {errorMsg && (
          <div
            data-testid="perp-error-banner"
            className="rounded-lg border border-rose-300 bg-rose-50 px-3 py-2 text-xs text-rose-950 font-bold flex items-center gap-2"
          >
            <AlertTriangle className="h-4 w-4 text-rose-700 shrink-0" />
            <span>{errorMsg}</span>
          </div>
        )}
      </div>
    </CollapsibleBox>
  );
};
