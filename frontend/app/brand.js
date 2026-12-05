const globeLines = (
  <>
    <circle cx="16" cy="16" r="13" />
    <ellipse cx="16" cy="16" rx="6" ry="13" transform="rotate(35 16 16)" />
    <ellipse cx="16" cy="16" rx="13" ry="5" transform="rotate(35 16 16)" />
  </>
);

// gradient: the hero-title treatment — an orange copy under the dither-masked ink copy, both in one grid cell.
// Styles live under .waterfront .brand .word in globals.css.
export default function Brand({ gradient = false }) {
  return (
    <a className="brand" href="/" aria-label="Prospect home">
      <svg aria-hidden="true" viewBox="0 0 32 32" width="29" height="29" fill="none" stroke="currentColor" strokeWidth="1.6">
        {globeLines}
      </svg>
      {gradient
        ? <span className="word"><span className="under" aria-hidden="true">prospect</span><span>prospect</span></span>
        : <span>prospect</span>}
    </a>
  );
}
