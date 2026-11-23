import type { Metadata } from "next";
import Link from "next/link";
import "./globals.css";

export const metadata: Metadata = {
  title: "FileFlow — All Your Files. One Simple Conversion Platform.",
  description:
    "Convert PDFs, documents, spreadsheets, presentations, and images in seconds. Simple, secure, and effortless.",
};

export default function RootLayout({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body>
        <header className="sticky top-0 z-40 border-b border-slate-200 bg-white/90 backdrop-blur">
          <nav
            className="mx-auto flex h-16 max-w-6xl items-center justify-between px-4 sm:px-6"
            aria-label="Main navigation"
          >
            <Link href="/" className="flex items-center gap-2 font-bold text-xl text-ink-900">
              <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-brand-600 text-white" aria-hidden="true">
                F
              </span>
              FileFlow
            </Link>
            <ul className="hidden items-center gap-6 text-sm font-medium text-ink-700 md:flex">
              <li><Link href="/">Home</Link></li>
              <li><Link href="/tools">All Tools</Link></li>
              <li><Link href="/pricing">Pricing</Link></li>
              <li><Link href="/about">About</Link></li>
            </ul>
            <div className="flex items-center gap-2">
              <Link
                href="/auth/signin"
                className="rounded-lg px-3 py-2 text-sm font-medium text-ink-700 hover:bg-slate-100"
              >
                Sign In
              </Link>
              <Link
                href="/auth/signup"
                className="rounded-lg bg-brand-600 px-4 py-2 text-sm font-medium text-white hover:bg-brand-700"
              >
                Get Started
              </Link>
            </div>
          </nav>
        </header>
        <main>{children}</main>
        <footer className="border-t border-slate-200 py-8">
          <div className="mx-auto max-w-6xl px-4 text-sm text-ink-500 sm:px-6">
            <p className="font-semibold text-ink-900">FileFlow</p>
            <p className="mt-1">
              Simple, secure file conversion. Guest files are deleted after 24
              hours; logged-in outputs after 7 days.
            </p>
          </div>
        </footer>
      </body>
    </html>
  );
}
