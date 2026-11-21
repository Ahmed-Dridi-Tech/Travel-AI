/** Inline SVG flag: Windows has no flag emoji, so 🇹🇳 would render as the letters "TN". */
export function TunisiaFlag({ className = "h-3.5 w-[21px]" }: { className?: string }) {
  return (
    <svg viewBox="0 0 30 20" className={`inline-block rounded-[2px] shadow-[0_0_0_1px_rgba(0,0,0,0.08)] ${className}`} role="img" aria-label="Tunisie">
      <rect width="30" height="20" fill="#E70013" />
      <circle cx="15" cy="10" r="5.6" fill="#fff" />
      <circle cx="14.2" cy="10" r="3.5" fill="#E70013" />
      <circle cx="15.2" cy="10" r="2.8" fill="#fff" />
      <path d="M15.9 8.3 16.5 9.7 18 9.8 16.9 10.8 17.2 12.2 15.9 11.5 14.7 12.2 15 10.8 13.9 9.8 15.4 9.7Z" fill="#E70013" />
    </svg>
  );
}
