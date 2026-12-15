import type { Metadata } from "next";
import localFont from "next/font/local";

import "./globals.css";
import { Providers } from "@/app/providers";

// Self-hosted from pinned npm packages (OFL): builds don't depend on Google Fonts' CSS,
// and browsers don't call Google for fonts.
const sans = localFont({
  src: "../node_modules/@fontsource-variable/space-grotesk/files/space-grotesk-latin-wght-normal.woff2",
  display: "swap",
  variable: "--font-sans",
  weight: "300 700"
});

const mono = localFont({
  src: "../node_modules/@fontsource-variable/jetbrains-mono/files/jetbrains-mono-latin-wght-normal.woff2",
  display: "swap",
  variable: "--font-mono",
  weight: "100 800"
});

export const metadata: Metadata = {
  title: "Aegis",
  description: "Agent governance control plane",
  icons: {
    icon: [{ url: "/favicon.ico", sizes: "48x48" }, { url: "/brand/favicon.png", type: "image/png" }],
    shortcut: "/favicon.ico",
    apple: "/brand/apple-touch-icon.png"
  }
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en" suppressHydrationWarning className={`${sans.variable} ${mono.variable}`}>
      <body suppressHydrationWarning className="font-sans">
        <Providers>{children}</Providers>
      </body>
    </html>
  );
}
