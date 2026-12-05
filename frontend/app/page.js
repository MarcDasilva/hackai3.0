import AsciiField from "./ascii-field";
import Dock from "./dock";
import Globe from "./globe";
import GoogleLogin from "./google-login";
import TorontoFooter from "./toronto-footer";

export default function Home() {
  return (
    <>
      <main id="atlas" className="shell">
        <Dock />
        <section className="atlas" aria-labelledby="atlas-title">
          <AsciiField />
          <div className="title-block">
            <noscript><style>{"html { --intro: 1 }"}</style></noscript>
            <h1 id="atlas-title"><span className="under" aria-hidden="true">prospect</span><span>prospect</span></h1>
            <div className="summary">
              <p className="introduction">Your collaborations, your field, your next introduction.</p>
            </div>
            <GoogleLogin />
          </div>
          <Globe>
            <article id="features" className="tour-stop">
              <div className="feature-copy">
                <h2>Map the<br />co-authors.</h2>
                <p>Pick a paper and see who worked together. Each connection leads back to the publication they share.</p>
                <div className="collaborators"><span>Ashish Vaswani</span><i aria-hidden="true" /><span>Noam Shazeer</span></div>
                <a className="method-link" href="https://arxiv.org/abs/1706.03762">Attention Is All You Need <span aria-hidden="true">↗</span></a>
              </div>
            </article>
            <article className="tour-stop">
              <div className="feature-copy">
                <h2>Rewind a<br />research career.</h2>
                <p>A profile snapshot shows what someone had published, where they worked, and which topics they studied by a given date.</p>
                <figure className="snapshot">
                  <figcaption>Example snapshot <time dateTime="2024-12-31">31 Dec 2024</time></figcaption>
                  <dl><div><dt>First publication</dt><dd>2011</dd></div><div><dt>Published works</dt><dd>84</dd></div></dl>
                </figure>
              </div>
            </article>
            <article className="tour-stop">
              <div className="feature-copy">
                <h2>Build your<br />own avatar.</h2>
                <p>Choose a starting face, shape its features, and export the finished avatar as a 3D model.</p>
                <div className="avatar-samples">
                  {["professor", "guide", "maker"].map(preset => (
                    <a key={preset} href={`/mii?who=${preset}`} aria-label={`Customize the ${preset} avatar`}>
                      <img src={`/miis/${preset}.png`} alt="" width="56" height="56" loading="lazy" />
                    </a>
                  ))}
                </div>
                <a className="method-link" href="/mii">Open avatar editor <span aria-hidden="true">↗</span></a>
              </div>
            </article>
          </Globe>
        </section>
      </main>
      <TorontoFooter />
    </>
  );
}
