// Self-hosted at build time by next/font: no request to Google at runtime, so the
// CSP can stay `font-src 'self'`.
//   Display  Big Shoulders Stencil   stencilled lettering, as on shipping containers
//   Body     Atkinson Hyperlegible Next   built for low-vision legibility (ops at 3 a.m.)
//   Mono     Martian Mono             versions, commands, logs (narrowed via `wdth`)
import { Atkinson_Hyperlegible_Next, Big_Shoulders_Stencil, Martian_Mono } from "next/font/google";

export const display = Big_Shoulders_Stencil({
  subsets: ["latin"],
  axes: ["opsz"],
  variable: "--font-display",
  display: "swap",
  adjustFontFallback: false, // Next has no metrics for this font; the CSS stack supplies the fallback
});

export const body = Atkinson_Hyperlegible_Next({
  subsets: ["latin"],
  variable: "--font-body",
  display: "swap",
  adjustFontFallback: false,
});

export const mono = Martian_Mono({
  subsets: ["latin"],
  axes: ["wdth"],
  variable: "--font-mono",
  display: "swap",
});
