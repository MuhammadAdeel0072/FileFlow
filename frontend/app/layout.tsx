import type { Metadata } from "next";
import Link from "next/link";
import "./globals.css";
import Header from "@/components/Header";
import { AuthProvider } from "@/lib/auth-context";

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
        <AuthProvider>
          <Header />
          <main>{children}</main>
          <footer className="border-t border-slate-200 py-8">
            <div className="mx-auto max-w-6xl px-4 text-sm text-ink-500 sm:px-6">
              <p className="font-semibold text-ink-900">FileFlow</p>
              <p className="mt-1">
                Simple, secure file conversion. Guest files are deleted after 24
                hours; logged-in outputs after 7 days.
              </p>
              <nav className="mt-4 flex flex-wrap gap-5" aria-label="Footer navigation">
                <Link href="/tools" className="font-medium text-ink-700 hover:text-brand-600">
                  All Tools
                </Link>
                <Link href="/pricing" className="font-medium text-ink-700 hover:text-brand-600">
                  Pricing
                </Link>
                <Link href="/about" className="font-medium text-ink-700 hover:text-brand-600">
                  About
                </Link>
                <Link href="/" className="font-medium text-ink-700 hover:text-brand-600">
                  Home
                </Link>
              </nav>
            </div>
          </footer>
        </AuthProvider>
      </body>
    </html>
  );
}
