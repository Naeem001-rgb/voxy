import type { Metadata } from "next";
import Link from "next/link";
import Nav from "@/components/site/Nav";
import Footer from "@/components/site/Footer";
import CopyButton from "@/components/site/CopyButton";
import { BRAND } from "@/lib/brand";

export const metadata: Metadata = {
  title: `Download ${BRAND.name}`,
  description: `Access your ${BRAND.name} download through the Creem customer portal.`,
  referrer: "no-referrer",
  robots: { index: false }, // checkout-return page: keep it out of search
};

// Creem authenticates the purchaser and serves the files attached to their order.
const CUSTOMER_PORTAL = "https://creem.io/portal/login";
const FILE_NAME = "voxy-1.0.1-linux-x64.tar.gz";

/* Static keycap — the site's KeyCap visual language, minus the demo
   animation (this page's one motion is the button, not the keys). */
function Key({ label }: { label: string }) {
  return (
    <span className="inline-flex h-7 min-w-[2.1rem] items-center justify-center rounded-md border border-ink/25 bg-white px-2 font-mono text-[12px] font-medium text-ink shadow-[0_2px_0_0_rgba(26,26,23,0.3)]">
      {label}
    </span>
  );
}

/* Copyable command block. Ink-dark container, cream code — stands out
   against the sand card; scrollbar suppressed, copy button on hover. */
function Command({ lines }: { lines: string[] }) {
  const text = lines.join("\n");
  return (
    <div className="group/cmd relative mt-2.5 rounded-lg bg-ink">
      <pre className="max-w-full overflow-x-auto px-3.5 py-2.5 font-mono text-[12.5px] leading-relaxed text-cream [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
        {lines.map((l) => (
          <div key={l} className="whitespace-pre">
            <span className="mr-2 select-none text-sun/80">$</span>
            {l}
          </div>
        ))}
      </pre>
      <CopyButton text={text} />
    </div>
  );
}

/* feature strip item: icon tile + title + one-line benefit */
function Feature({ icon, title, sub }: { icon: React.ReactNode; title: string; sub: string }) {
  return (
    <div className="text-center">
      <span className="mx-auto flex h-10 w-10 items-center justify-center rounded-xl bg-white text-ink shadow-[0_8px_20px_-12px_rgba(26,26,23,0.3)]">
        {icon}
      </span>
      <p className="mt-2.5 text-[13px] font-medium text-ink">{title}</p>
      <p className="mt-0.5 text-[12px] leading-snug text-inksoft">{sub}</p>
    </div>
  );
}

const stroke = {
  fill: "none",
  stroke: "currentColor",
  strokeWidth: 1.8,
  strokeLinecap: "round" as const,
  strokeLinejoin: "round" as const,
};

/* ── page ────────────────────────────────────────────────────────── */

export default function ThanksPage() {
  return (
    <>
      <Nav />
      <main className="mx-auto w-full max-w-2xl px-6 pb-24 pt-[clamp(40px,6vw,72px)] text-center">
        <h1 className="font-serif text-[clamp(40px,6vw,58px)] leading-[1.05] tracking-[-0.01em] text-ink">
          Download {BRAND.name}
        </h1>
        <p className="mx-auto mt-5 max-w-[46ch] text-[16px] leading-relaxed text-inksoft">
          Sign in to Creem with the email you used at checkout to access your
          purchased files. You can also open the portal from your receipt.
        </p>

        {/* ── get started strip ── */}
        <section className="mt-6 rounded-[26px] bg-sand p-6 text-left sm:p-7" aria-label="Get started">
          <div className="flex flex-col gap-5 sm:flex-row sm:items-center sm:justify-between">
            <div className="flex min-w-0 items-center gap-4">
              <span className="flex h-12 w-12 shrink-0 items-center justify-center rounded-2xl bg-white text-ink shadow-[0_10px_30px_-14px_rgba(26,26,23,0.25)]">
                <svg viewBox="0 0 24 24" className="h-[22px] w-[22px]" {...stroke} aria-hidden>
                  <path d="M12 19v3" />
                  <path d="M19 10v2a7 7 0 0 1-14 0v-2" />
                  <rect x="9" y="2" width="6" height="13" rx="3" />
                </svg>
              </span>
              <div className="min-w-0">
                <h3 className="text-[16px] font-semibold text-ink">
                  Get started with {BRAND.name}
                </h3>
                <p className="mt-1 text-[13.5px] leading-relaxed text-inksoft">
                  Download the app, run one command, and dictate in any
                  field — browser, editor, terminal.
                </p>
              </div>
            </div>
            <a
              href={CUSTOMER_PORTAL}
              className="group flex shrink-0 items-center gap-3 rounded-full bg-ink py-2 pl-5 pr-2 text-[14px] font-semibold text-cream transition-transform duration-200 hover:scale-[1.03]"
            >
              Open purchase portal
              <span className="flex h-8 w-8 items-center justify-center rounded-full bg-sun text-ink transition-transform duration-200 group-hover:translate-y-0.5">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" className="h-4 w-4" aria-hidden>
                  <path d="M12 4v11m0 0 4-4m-4 4-4-4M5 20h14" />
                </svg>
              </span>
            </a>
          </div>

          {/* install steps, tucked under the CTA in the same card */}
          <ol className="mt-7 grid gap-6 border-t border-line pt-6 text-left sm:grid-cols-3">
            <li>
              <p className="text-[14px] font-medium text-ink">
                <span className="mr-2 inline-flex h-5 w-5 items-center justify-center rounded-full bg-ink font-mono text-[10.5px] text-cream">1</span>
                Unpack
              </p>
              <Command lines={[`tar -xzf ${FILE_NAME}`, "cd voxy-1.0.1"]} />
            </li>
            <li className="flex flex-col">
              <p className="text-[14px] font-medium text-ink">
                <span className="mr-2 inline-flex h-5 w-5 items-center justify-center rounded-full bg-ink font-mono text-[10.5px] text-cream">2</span>
                Install
              </p>
              <Command lines={["bash install.sh"]} />
              {/* flex-1 pins the caption to the same baseline row as the
                 Dictate step's keycap text, whatever the block heights */}
              <p className="mt-auto pt-2 text-[12.5px] leading-relaxed text-inksoft">
                Asks for your free Groq key and sets up the service.
              </p>
            </li>
            <li className="flex flex-col">
              <p className="text-[14px] font-medium text-ink">
                <span className="mr-2 inline-flex h-5 w-5 items-center justify-center rounded-full bg-ink font-mono text-[10.5px] text-cream">3</span>
                Dictate
              </p>
              <div className="mb-auto mt-2.5 flex flex-wrap items-center gap-x-1.5 gap-y-2 text-[12.5px] text-inksoft">
                <Key label="Ctrl" />
                <Key label="Shift" />
                <span>speak,</span>
                <Key label="Ctrl" />
                <Key label="V" />
              </div>
              <p className="text-[12.5px] leading-relaxed text-inksoft">
                — text lands at your cursor.
              </p>
            </li>
          </ol>
        </section>

        {/* ── quiet feature strip ── */}
        <section className="mt-10 grid grid-cols-2 gap-6 sm:grid-cols-4" aria-label="What you get">
          <Feature
            title="Whisper large-v3"
            sub="The most accurate speech model"
            icon={
              <svg viewBox="0 0 24 24" className="h-[18px] w-[18px]" {...stroke} aria-hidden>
                <rect x="9" y="3" width="6" height="11" rx="3" />
                <path d="M5 11a7 7 0 0 0 14 0M12 18v3" />
              </svg>
            }
          />
          <Feature
            title="Instant"
            sub="Whole transcript pasted at once"
            icon={
              <svg viewBox="0 0 24 24" className="h-[18px] w-[18px]" {...stroke} aria-hidden>
                <path d="M13 2 4.5 13.5H11l-1 8.5L19.5 10H13z" />
              </svg>
            }
          />
          <Feature
            title="Private"
            sub="Your Groq key, your audio"
            icon={
              <svg viewBox="0 0 24 24" className="h-[18px] w-[18px]" {...stroke} aria-hidden>
                <rect x="4" y="10" width="16" height="10" rx="2" />
                <path d="M8 10V7a4 4 0 0 1 8 0v3" />
              </svg>
            }
          />
          <Feature
            title="Any app"
            sub="Works in every text field"
            icon={
              <svg viewBox="0 0 24 24" className="h-[18px] w-[18px]" {...stroke} aria-hidden>
                <rect x="2" y="4" width="20" height="14" rx="2" />
                <path d="M8 21h8M12 18v3" />
              </svg>
            }
          />
        </section>

        <p className="mt-10 text-[13px] text-inksoft">
          <Link href="/#pricing" className="font-medium text-ink underline decoration-sun decoration-2 underline-offset-2 hover:decoration-clay">
            Back to pricing
          </Link>
          {" · "}
          Need help?{" "}
          <a href="/contact" className="font-medium text-ink underline decoration-sun decoration-2 underline-offset-2 hover:decoration-clay">
            Contact support
          </a>
          {" · "}
          <a href="https://console.groq.com/keys" target="_blank" rel="noopener noreferrer" className="font-medium text-ink underline decoration-sun decoration-2 underline-offset-2 hover:decoration-clay">
            Get a free Groq key
          </a>
        </p>
      </main>
      <Footer />
    </>
  );
}
