import Image from "next/image";
import Link from "next/link";

import { cn } from "@/lib/utils";

type LogoMarkProps = {
  href?: string | null;
  /** The full AEGIS wordmark, or just the symbol (collapsed sidebar, tight spaces). */
  variant?: "wordmark" | "symbol";
  /** Pixel height of the logo */
  size?: number;
  className?: string;
};

const WORDMARK_ASPECT = 922 / 160; // public/brand/wordmark.png (w / h)

/** Aegis logo: the symbol-and-AEGIS wordmark, or the symbol alone. */
export function LogoMark({ href = "/dashboard", variant = "symbol", size = 28, className }: LogoMarkProps) {
  const wordmark = variant === "wordmark";
  const width = wordmark ? Math.round(size * WORDMARK_ASPECT) : size;

  const frame = (
    <span className={cn("relative inline-block shrink-0 align-middle", className)} style={{ height: size, width }}>
      <Image
        src={wordmark ? "/brand/wordmark.png" : "/brand/symbol.png"}
        alt="Aegis"
        fill
        priority
        sizes={`${width}px`}
        className="object-contain object-left"
      />
    </span>
  );

  if (!href) return frame;

  return (
    <Link
      href={href}
      aria-label="Aegis home"
      className="inline-flex items-center rounded-sm focus:outline-none focus-visible:ring-2 focus-visible:ring-ring"
    >
      {frame}
    </Link>
  );
}
