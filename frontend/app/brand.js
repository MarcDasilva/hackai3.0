const globeLines = (
  <>
    <circle cx="16" cy="16" r="13" />
    <ellipse cx="16" cy="16" rx="6" ry="13" transform="rotate(35 16 16)" />
    <ellipse cx="16" cy="16" rx="13" ry="5" transform="rotate(35 16 16)" />
  </>
);

export default function Brand({ outlined = false }) {
  return (
    <a className="brand" href="/" aria-label="Prospect home">
      <svg aria-hidden="true" viewBox="0 0 32 32" width="29" height="29" fill="none" stroke="currentColor" strokeWidth="1.6">
        {outlined && <g stroke="#000" strokeWidth="2.2">{globeLines}</g>}
        {globeLines}
      </svg>
      <span>prospect</span>
    </a>
  );
}
