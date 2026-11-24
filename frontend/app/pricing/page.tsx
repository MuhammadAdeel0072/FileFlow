import Link from "next/link";
import { CheckCircle2 } from "lucide-react";

const freeFeatures = [
  "10 conversions per month",
  "Up to 25 MB per file",
  "30-day conversion history",
  "Standard conversion queue",
  "No account needed to try — guest conversions work right away",
];

const proFeatures = [
  "Unlimited conversions, subject to fair use",
  "Up to 100 MB per file",
  "365-day conversion history",
  "Priority conversion queue",
  "Everything in Free",
];

function PlanCard({
  name,
  price,
  tagline,
  features,
  highlighted,
}: {
  name: string;
  price: string;
  tagline: string;
  features: string[];
  highlighted?: boolean;
}) {
  return (
    <section
      className={`rounded-xl border p-5 shadow-sm ${
        highlighted
          ? "border-brand-600 bg-brand-50"
          : "border-slate-200 bg-white"
      }`}
      aria-labelledby={`${name.toLowerCase()}-plan`}
    >
      <h2 id={`${name.toLowerCase()}-plan`} className="text-xl font-bold text-ink-900">
        {name}
      </h2>
      <p className="mt-1 text-3xl font-bold text-ink-900">{price}</p>
      <p className="mt-1 text-sm text-ink-500">{tagline}</p>
      <ul className="mt-4 space-y-2">
        {features.map((feature) => (
          <li key={feature} className="flex items-start gap-2 text-sm text-ink-700">
            <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-brand-600" aria-hidden="true" />
            {feature}
          </li>
        ))}
      </ul>
      {highlighted ? (
        <p className="mt-6 rounded-lg bg-white px-4 py-3 text-sm text-ink-700 ring-1 ring-slate-200">
          Pro is not available to buy yet. There is no checkout and no
          payment — this page will say so when Pro launches.
        </p>
      ) : (
        <p className="mt-6">
          <Link
            href="/auth/register"
            className="inline-block rounded-lg bg-brand-600 px-5 py-3 text-sm font-medium text-white hover:bg-brand-700"
          >
            Create a free account
          </Link>
        </p>
      )}
    </section>
  );
}

export default function PricingPage() {
  return (
    <div className="mx-auto max-w-6xl px-4 py-10 sm:px-6">
      <h1 className="text-3xl font-bold text-ink-900">Pricing</h1>
      <p className="mt-2 max-w-2xl text-ink-500">
        Start free — convert files without an account, or sign up for a free
        account to keep 30 days of history. Pro adds bigger files, priority
        conversion and a full year of history.
      </p>

      <div className="mt-8 grid gap-4 md:grid-cols-2">
        <PlanCard
          name="Free"
          price="Free"
          tagline="For occasional conversions."
          features={freeFeatures}
        />
        <PlanCard
          name="Pro"
          price="Coming soon"
          tagline="For heavy, everyday use."
          features={proFeatures}
          highlighted
        />
      </div>

      <section
        className="mt-10 rounded-xl border border-slate-200 bg-white p-5 shadow-sm"
        aria-labelledby="limits-heading"
      >
        <h2 id="limits-heading" className="text-xl font-bold text-ink-900">
          Limits that apply to everyone
        </h2>
        <ul className="mt-3 list-disc space-y-1 pl-5 text-sm text-ink-700">
          <li>Guest files are deleted after 24 hours; signed-in users&apos; files after 7 days.</li>
          <li>Download links expire after 60 minutes.</li>
          <li>Free accounts are limited to 10 conversions per calendar month.</li>
          <li>Pro conversions are unlimited, subject to fair use.</li>
        </ul>
        <p className="mt-3 text-sm text-ink-500">
          Questions? See the{" "}
          <Link href="/about" className="font-medium text-brand-600 hover:underline">
            About page
          </Link>{" "}
          for how FileFlow handles your files.
        </p>
      </section>
    </div>
  );
}
