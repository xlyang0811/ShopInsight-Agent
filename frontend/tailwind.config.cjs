/**
 * Tailwind CSS 主题配置
 * 明亮数据工作台风格：浅色基底 + 白色卡片 + 香槟金强调色
 * 语义 token 名称保持不变，便于组件复用；色值改为浅色主题适配。
 */
/** @type {import("tailwindcss").Config} */
module.exports = {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      fontFamily: {
        sans: [
          '"Inter"',
          '"Noto Sans SC"',
          '"PingFang SC"',
          '"Microsoft YaHei"',
          "sans-serif",
        ],
        mono: ['"JetBrains Mono"', '"SFMono-Regular"', "Consolas", "monospace"],
      },
      colors: {
        // 浅色表面层级：页面底 → 卡片 → 次级面 → 略深面
        base: "#faf9f6",
        surface: "#ffffff",
        raised: "#f2f0ea",
        overlay: "#f4f1ea",
        // 新增：承接深色主题里 bg-white/[0.x] 与 border-white/[0.x] 的浅色等价物
        line: "#e8e4dd",
        wash: "#f2f0ea",
        "wash-strong": "#f4f1ea",
        // 文本：浅底上保证足够对比度
        ink: "#262526",
        subtle: "#5b554b",
        faint: "#736b62",
        // 品牌强调：炭黑与香槟金，保证白字与浅底都清晰
        brand: "#414246",
        "brand-strong": "#292a2c",
        "brand-soft": "#414246",
        accent: "#786035",
        // 语义状态
        success: "#292a2c",
        warn: "#934039",
        danger: "#d6453d",
      },
      boxShadow: {
        panel: "0 20px 60px rgba(38, 37, 38, 0.10)",
        card: "0 8px 28px rgba(38, 37, 38, 0.07)",
        glow: "0 0 0 1px rgba(170, 143, 89, 0.25), 0 12px 36px rgba(170, 143, 89, 0.14)",
        inset: "inset 0 1px 0 rgba(255, 255, 255, 0.9)",
      },
      backgroundImage: {
        "brand-gradient": "linear-gradient(135deg, #56545a 0%, #414246 55%, #292a2c 140%)",
        "surface-gradient": "linear-gradient(160deg, #ffffff 0%, #f9f6ef 100%)",
      },
      keyframes: {
        "fade-up": {
          "0%": { transform: "translateY(8px)" },
          "100%": { transform: "translateY(0)" },
        },
        "pulse-soft": {
          "0%, 100%": { opacity: "1" },
          "50%": { opacity: "0.45" },
        },
        "bar-grow": {
          "0%": { transform: "scaleX(0)" },
          "100%": { transform: "scaleX(1)" },
        },
      },
      animation: {
        "fade-up": "fade-up 0.35s ease-out both",
        "pulse-soft": "pulse-soft 1.8s ease-in-out infinite",
        "bar-grow": "bar-grow 0.7s cubic-bezier(0.22, 1, 0.36, 1) both",
      },
    },
  },
  plugins: [],
};
