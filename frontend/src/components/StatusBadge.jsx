import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  FileEdit,
  Loader2,
  ShieldCheck,
  XCircle,
} from "lucide-react";

const STATUS_MAP = {
  draft: {
    label: "Draft",
    classes: "bg-slate-800 text-slate-200 border-slate-700",
    Icon: FileEdit,
  },
  awaiting_approval: {
    label: "Awaiting Approval",
    classes: "bg-amber-500/15 text-amber-300 border-amber-500/30",
    Icon: Clock,
  },
  approved: {
    label: "Approved",
    classes: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
    Icon: ShieldCheck,
  },
  scheduled: {
    label: "Scheduled",
    classes: "bg-sky-500/15 text-sky-300 border-sky-500/30",
    Icon: Clock,
  },
  publishing: {
    label: "Publishing",
    classes: "bg-indigo-500/15 text-indigo-300 border-indigo-500/30",
    Icon: Loader2,
    spin: true,
  },
  published: {
    label: "Published",
    classes: "bg-emerald-500/20 text-emerald-200 border-emerald-400/40",
    Icon: CheckCircle2,
  },
  partially_published: {
    label: "Partially Published",
    classes: "bg-amber-500/20 text-amber-200 border-amber-400/40",
    Icon: AlertTriangle,
  },
  failed: {
    label: "Failed",
    classes: "bg-rose-500/15 text-rose-300 border-rose-500/30",
    Icon: XCircle,
  },
};

export function StatusBadge({ status, approved = false }) {
  const effectiveKey =
    status === "awaiting_approval" && approved ? "approved" : status || "draft";
  const cfg = STATUS_MAP[effectiveKey] || STATUS_MAP.draft;
  const { Icon } = cfg;

  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-medium ${cfg.classes}`}
    >
      <Icon className={`h-3.5 w-3.5 ${cfg.spin ? "animate-spin" : ""}`} aria-hidden="true" />
      <span>{cfg.label}</span>
    </span>
  );
}
