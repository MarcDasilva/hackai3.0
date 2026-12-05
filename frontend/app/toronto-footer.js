import Brand from "./brand";
import skyline from "./toronto-ascii.json";

// Luminance-to-ASCII conversion of TheWxResearcher's CC0 Centre Island photograph.
// https://commons.wikimedia.org/wiki/File:Toronto_Skyline_viewed_from_Centre_Island.jpg

export default function TorontoFooter() {
  return (
    <footer className="toronto-footer">
      <div className="waterfront">
        <div className="skyline-print" role="img" aria-label="The CN Tower and downtown Toronto seen across Lake Ontario, rendered in ASCII from a photograph.">
          <pre aria-hidden="true">{skyline.join("\n")}</pre>
        </div>
        <Brand gradient />
      </div>
    </footer>
  );
}
