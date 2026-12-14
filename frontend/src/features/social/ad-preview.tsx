import {privateMediaUrl} from '@/api/client';

export function ReelsPreview({playUrl, posterUrl, identity, primaryText, headline, cta}: {
  playUrl: string; posterUrl?: string; identity: string; primaryText: string; headline?: string; cta?: string | null;
}) {
  return <figure className="mx-auto w-full max-w-72 overflow-hidden rounded-xl border bg-card">
    <div className="bg-black text-white">
      <div className="flex items-center justify-between gap-3 px-3 py-2 text-xs">
        <span className="break-words font-semibold">{identity}</span>
        <span>Sponsored</span>
      </div>
      <video className="aspect-[9/16] max-h-80 w-full object-contain" controls playsInline preload="metadata"
        src={privateMediaUrl(playUrl)} poster={privateMediaUrl(posterUrl)} aria-label="Exact advertisement video" />
    </div>
    <div className="grid gap-2 break-words p-3 text-sm">
      {headline && <p className="font-semibold">{headline}</p>}
      {primaryText && <p className="whitespace-pre-wrap">{primaryText}</p>}
      {cta && <p className="rounded-md bg-primary px-3 py-2 text-center font-medium text-primary-foreground">{cta}</p>}
    </div>
    <figcaption className="border-t px-3 py-2 text-xs text-muted-foreground">Reels-style preview</figcaption>
  </figure>;
}

const dailyMilliseconds = 24 * 60 * 60 * 1000;
const daysFormat = new Intl.NumberFormat(undefined, {maximumFractionDigits: 2});

export const currencyDigits = (currency: string) => new Intl.NumberFormat('en', {style: 'currency', currency})
  .resolvedOptions().maximumFractionDigits ?? 2;

export function formatMoney(amount: number, currency: string) {
  return new Intl.NumberFormat(undefined, {style: 'currency', currency}).format(amount);
}

export function BudgetSummary({amount, currency, start, end}: {
  amount: number; currency: string; start?: string; end?: string;
}) {
  const days = start && end ? (Date.parse(end) - Date.parse(start)) / dailyMilliseconds : NaN;
  const hasBudget = Number.isFinite(amount) && amount > 0;
  return <dl className="grid gap-3 rounded-lg border bg-card p-3 text-sm sm:grid-cols-3">
    <div><dt className="text-muted-foreground">Lifetime budget</dt><dd className="font-semibold">{hasBudget ? `${formatMoney(amount, currency)} ${currency}` : '—'}</dd></div>
    <div><dt className="text-muted-foreground">Duration</dt><dd className="font-semibold">{days > 0 ? `${daysFormat.format(days)} ${days === 1 ? 'day' : 'days'}` : '—'}</dd></div>
    <div><dt className="text-muted-foreground">Est. average daily budget</dt><dd className="font-semibold">{hasBudget && days > 0 ? formatMoney(amount / days, currency) : '—'}</dd></div>
  </dl>;
}

export function ReviewDetails({items}: {items: [string, string][]}) {
  return <dl className="grid gap-3 rounded-lg border p-4 text-sm sm:grid-cols-2">
    {items.map(([label, value]) => <div key={label}>
      <dt className="font-semibold">{label}</dt>
      <dd className="whitespace-pre-wrap break-words">{value || '—'}</dd>
    </div>)}
  </dl>;
}
