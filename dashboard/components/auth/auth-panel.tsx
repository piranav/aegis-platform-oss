import Link from "next/link";
import type * as React from "react";

import { LogoMark } from "@/components/brand/logo-mark";
import { cn } from "@/lib/utils";

export function AuthPanel({
  title,
  detail,
  children,
  footer
}: {
  title: string;
  detail: string;
  children: React.ReactNode;
  footer?: React.ReactNode;
}) {
  return (
    <main className="relative min-h-screen overflow-hidden bg-background">
      <div aria-hidden className="pointer-events-none fixed inset-0 hud-dots opacity-[0.32]" />
      <div aria-hidden className="pointer-events-none fixed inset-0 hud-scanline opacity-50" />
      <div className="relative mx-auto flex min-h-screen w-full max-w-6xl items-center justify-center px-4 py-10">
        <section className="grid w-full gap-6 lg:grid-cols-[360px_460px] lg:items-center lg:justify-center">
          <div className="hidden space-y-5 lg:block">
            <div className="inline-flex flex-col items-end gap-2">
              <Link href="/" className="inline-flex items-center">
                <LogoMark variant="wordmark" size={44} href={null} />
              </Link>
            </div>
            <div className="pt-6">
              <h1 className="text-3xl font-semibold tracking-normal text-balance">{title}</h1>
              <p className="mt-2 max-w-sm text-sm leading-6 text-muted-foreground">{detail}</p>
            </div>
          </div>
          <div className={cn("relative rounded-sm border border-border/80 bg-card/90 p-5 shadow-2xl backdrop-blur-md hud-brackets")}>
            <div className="mb-5 flex items-center gap-3 lg:hidden">
              <LogoMark variant="symbol" size={36} href={null} />
              <div>
                <div className="font-medium">{title}</div>
                <div className="text-sm text-muted-foreground">{detail}</div>
              </div>
            </div>
            {children}
            {footer ? <div className="mt-5 border-t pt-4 text-sm text-muted-foreground">{footer}</div> : null}
          </div>
        </section>
      </div>
    </main>
  );
}
