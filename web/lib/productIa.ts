/**
 * Luma product information architecture
 *
 * One story: a vision inference platform on a real photo workload.
 * Landing order = budget (result) → reliability → observability.
 */

export const STUDIO_HOME = "/studio";

/**
 * Showcase Studio Agent — three ladder steps:
 * 1. select top-10 → 2. style chips → 3. find guitarist (verified only)
 */
export const STUDIO_SELECT_PROMPTS = ["帮我选出得分最高的 10 张"] as const;

/** Phase 2: after first select — multiple film / dreamcore grades. */
export const STUDIO_STYLE_PROMPTS = [
  "试试修成 Cinestill 800T 风格",
  "试试修成 Kodak Portra 暖调风格",
  "试试修成富士 Superia 青绿风格",
  "试试修成梦核式修图风格",
  "试试修成 HP5 银盐黑白风格",
] as const;

/** Phase 3: after a style has been applied — single verified subject search. */
export const STUDIO_FIND_PROMPTS = ["找出吉他手弹琴的特写"] as const;

/**
 * Gallery ChatDock recipe chips — prompts are phrased to hit ``intent_router``
 * (or clear SEMANTIC_HINTS) so users discover the real curation contract.
 */
export const GALLERY_RECIPE_CHIPS = [
  { id: "deliverable", label: "交片 10 张", prompt: "选出10张交片" },
  { id: "social", label: "朋友圈", prompt: "适合发朋友圈的10张" },
  { id: "energy", label: "最炸", prompt: "选出最炸的10张" },
  { id: "peak", label: "高潮瞬间", prompt: "高潮瞬间最好的10张" },
  { id: "slow", label: "慢门", prompt: "找慢门长曝光" },
  { id: "quality", label: "剔糊", prompt: "把糊的、过曝的先剔掉" },
] as const;

/** Longer freeform examples under the recipe chips (fuzzy / film path). */
export const GALLERY_SEMANTIC_SUGGESTIONS = [
  "找出吉他手弹琴的特写",
  "有孤独感的照片",
  "试试修成 Cinestill 800T 风格",
] as const;

export const LANDING_HERO = {
  title: "把有限的模型预算，花在对的照片上。",
  subtitle: "一套跑在真实演出摄影上的视觉推理平台：可恢复、可追踪、可评估。",
  /** Bundled EXIF-stripped copy so the Vercel showcase stays stable. */
  backgroundSrc: "/showcase/landing-hero.jpg",
  cta: { label: "看结果", href: "#budget" },
} as const;

/** Size of the real archive behind every number on the page (README, reports/taste). */
export const LANDING_FACTS = [
  { value: "37", label: "场演出" },
  { value: "66,056", label: "张照片" },
  { value: "2,297", label: "张真实交付" },
] as const;

export type NavLink = {
  label: string;
  href: string;
  description?: string;
};

export const LANDING_NAV: NavLink[] = [
  { label: "花得对", href: "#budget" },
  { label: "跑得稳", href: "#reliability" },
  { label: "看得清", href: "#observability" },
];

/** Holdout replay, copied from reports/taste/admission.json. Percent of delivered moments the VLM saw. */
export const LANDING_BUDGET_RESULT = {
  heuristic: 50.3,
  taste: 55.1,
  shows: [
    { show: "2026-08-08", heuristic: 56.4, taste: 63.4 },
    { show: "2026-08-15", heuristic: 23.2, taste: 39.3 },
    { show: "2026-08-23", heuristic: 82.1, taste: 85.3 },
    { show: "2026-08-26", heuristic: 55.3, taste: 68.0 },
    { show: "2026-08-28", heuristic: 70.0, taste: 80.0 },
    { show: "2026-10-02", heuristic: 39.2, taste: 47.1 },
    { show: "2026-10-02", heuristic: 49.1, taste: 56.6 },
    { show: "2026-10-02", heuristic: 70.3, taste: 75.0 },
    { show: "2026-10-02", heuristic: 47.9, taste: 50.4 },
    { show: "2026-10-17", heuristic: 29.2, taste: 27.1 },
    { show: "2026-10-17", heuristic: 32.1, taste: 32.7 },
    { show: "2026-10-31", heuristic: 30.0, taste: 36.2 },
    { show: "2026-11-06", heuristic: 28.6, taste: 28.6 },
    { show: "2026-12-05", heuristic: 90.9, taste: 81.8 },
  ],
} as const;

export const LANDING_RELIABILITY = [
  { title: "任务可恢复", body: "任务状态存在数据库里，队列只传编号。进程崩溃后能接着跑，过期的 Worker 不会覆盖新结果。" },
  { title: "并发有上限", body: "模型请求走优先级队列。处理不过来时排队或拒绝，不会把机器压垮。" },
  { title: "模型可降级", body: "主模型超时或出错时切换到备用模型，并记录这次结果来自哪里。" },
] as const;

export const LANDING_OBSERVABILITY = [
  { title: "每次调用都有记录", body: "任务、模型、耗时、重试和产物写进同一份账本，可以从一张照片追到一次请求。", href: "/infra", link: "打开控制台" },
  { title: "改动先过评测", body: "用真实交付记录回放，新策略和旧策略在相同调用次数下比较，不达标的结果也照实保留。", href: "/eval", link: "查看评测" },
] as const;

export type LandingBrainCounts = {
  jobs: number;
  events: number;
  artifacts: number;
  sessions: number;
  photos: number;
  snapshots: number;
};

export const LANDING_BRAIN_FALLBACK_COUNTS: LandingBrainCounts = {
  jobs: 0,
  events: 0,
  artifacts: 0,
  sessions: 50,
  photos: 573,
  snapshots: 0,
};

export type LandingInfraMetrics = {
  queue_depth: number;
  workers_online: number;
  workers_total: number;
  retry_pending: number;
  recovery_requeues: number;
  pipeline_active: number;
  monitoring_snapshots: number;
  dead_letter: number;
  /** Cumulative ledger totals — preferred for idle showcase snapshots. */
  jobs_total?: number;
  model_runs_total?: number;
};

export const LANDING_INFRA_FALLBACK_METRICS: LandingInfraMetrics = {
  queue_depth: 0,
  workers_online: 0,
  workers_total: 0,
  retry_pending: 0,
  recovery_requeues: 0,
  pipeline_active: 0,
  monitoring_snapshots: 0,
  dead_letter: 0,
  jobs_total: 0,
  model_runs_total: 0,
};

export const LANDING_FOOTER_LINKS: NavLink[] = [
  { label: "GitHub", href: "https://github.com/postrockicecola/livehouse-photo-agent" },
  { label: "Gallery", href: "/gallery" },
  { label: "Studio", href: "/studio" },
  { label: "Infra", href: "/infra" },
  { label: "Eval", href: "/eval" },
];

/** App shell — primary work routes (Studio / Gallery / Infra). */
export const APP_PRIMARY_NAV: NavLink[] = [
  { label: "Studio", href: "/studio" },
  { label: "Gallery", href: "/gallery" },
  { label: "Infra", href: "/infra" },
];

/** App shell — secondary routes. */
export const APP_MORE_NAV: NavLink[] = [
  { label: "Eval", href: "/eval" },
  { label: "Settings", href: "/config" },
  { label: "Site", href: "/" },
];
