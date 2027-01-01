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
  /** One entry per line, so a word is never split. */
  titleLines: ["一场演出上千张照片，", "让系统先挑一遍。"],
  subtitle: "先用规则和我以前的交付记录筛一遍，再把其中一部分交给视觉大模型打分。",
  /** Bundled EXIF-stripped copy so the Vercel showcase stays stable. */
  backgroundSrc: "/showcase/landing-hero.jpg",
  cta: { label: "看测试结果", href: "#budget" },
} as const;

/** Size of the real archive behind every number on the page (README, reports/taste). */
export const LANDING_FACTS = [
  { value: "37", label: "场演出" },
  { value: "66,056", label: "张照片" },
  { value: "2,297", label: "张最后交付" },
] as const;

export type NavLink = {
  label: string;
  href: string;
  description?: string;
};

export const LANDING_NAV: NavLink[] = [
  { label: "挑片效果", href: "#budget" },
  { label: "任务运行", href: "#reliability" },
  { label: "记录和评测", href: "#observability" },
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
  { title: "中断后继续", body: "任务状态存在 SQLite 里，Celery 队列只传任务编号。进程崩了可以重新领取任务，旧进程不会覆盖新结果。" },
  { title: "限制并发", body: "模型请求先进优先级队列，同时处理的数量有上限，排满了就拒绝新请求。" },
  { title: "备用模型", body: "主模型超时或报错时换备用模型，并记下结果是哪个模型给的。" },
] as const;

export const LANDING_OBSERVABILITY = [
  { title: "运行记录", body: "任务状态、用了哪个模型、耗时和重试都存在数据库里，可以在控制台里查。", href: "/infra", link: "打开控制台" },
  { title: "评测", body: "改了挑片方法，就用以前的演出重跑一遍，和旧方法比。没达标的结果也放在评测页里。", href: "/eval", link: "查看评测" },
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
