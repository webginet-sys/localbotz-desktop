/**
 * LocalBotz design tokens — Webginet Team.
 *
 * Mirrors the sidecar token model (sidecar/design_intelligence.py)
 * and the CSS variables already defined in src/index.css. The CSS
 * variables stay the runtime source for theming; this module is the
 * typed reference the Design Intelligence page renders and other
 * pages can import instead of hard-coding values.
 */
export const DESIGN_TOKENS = {
  color: {
    light: {
      bg: "#f7fafa", surface: "#ffffff", text: "#1f2937",
      muted: "#52606d", border: "#d9e2e2", accent: "#0f766e",
      onAccent: "#ffffff", accentSoft: "#e6f4f1",
      danger: "#b91c1c", success: "#15803d", warning: "#92400e",
    },
    dark: {
      bg: "#0f172a", surface: "#1e293b", text: "#e2e8f0",
      muted: "#a8b6c6", border: "#334155", accent: "#5eead4",
      onAccent: "#042f2e", accentSoft: "#134e4a",
      danger: "#fca5a5", success: "#86efac", warning: "#fcd34d",
    },
  },
  typography: {
    fontUi: "-apple-system, 'Segoe UI', Roboto, sans-serif",
    fontCode: "ui-monospace, Menlo, Consolas, monospace",
    scale: { caption: 12, body: 14, bodyLg: 16, h3: 18, h2: 22, h1: 28, display: 36 },
    weights: { regular: 400, medium: 500, semibold: 600, bold: 700 },
    lineHeight: { body: 1.5, heading: 1.2 },
  },
  spacing: { base: 4, scale: [0, 4, 8, 12, 16, 20, 24, 32, 40, 48, 64] },
  radius: { sm: 6, md: 8, lg: 12, xl: 16, pill: 999 },
  shadow: {
    sm: "0 1px 2px rgba(15,23,42,.08)",
    md: "0 4px 16px rgba(15,23,42,.12)",
    lg: "0 12px 32px rgba(15,23,42,.18)",
  },
  breakpoints: { mobile: 0, tablet: 640, desktop: 1024, wide: 1280 },
  animation: {
    fast: 120, base: 200, slow: 320,
    easing: "cubic-bezier(.2,.8,.2,1)",
    reducedMotion: "respect prefers-reduced-motion",
  },
  accessibility: {
    minContrastBody: 4.5, minContrastLarge: 3.0,
    minTouchTarget: 44, focusVisible: true,
    rules: [
      "Body text contrast at least 4.5:1, large text 3:1.",
      "Interactive targets at least 44x44 px on touch.",
      "Every input has a visible label; errors are text, not colour alone.",
      "Keyboard focus is always visible; order follows the visual order.",
      "Images carry alt text or are marked decorative.",
      "Motion respects prefers-reduced-motion.",
    ],
  },
} as const;

export const DESIGN_MODULES = [
  "b2c-ecommerce", "b2b-commerce", "marketplace",
  "restaurant-management", "food-delivery", "product-catalog",
  "order-management", "inventory", "supply-chain",
  "vendor-management", "customer-management", "delivery",
  "admin-dashboard", "analytics-bi", "general",
] as const;

export const DESIGN_STYLES = [
  "premium-minimal", "enterprise-dashboard", "modern-saas",
  "marketplace", "food-delivery", "editorial",
  "conversion-ecommerce", "data-dense-admin",
] as const;
