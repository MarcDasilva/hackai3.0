import AsciiField from "./ascii-field";
import AvatarStage from "./avatar-stage";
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
                <div className="feature-figure" aria-hidden="true"><AvatarStage figure="explorer" /></div>
                <h2>Tell it your work.<br />It finds your people.</h2>
                <p>Drop in a resume and a few papers, answer three questions from your figure, and Prospect reads the web for the researchers whose work sits next to yours, ranked and with the evidence.</p>
              </div>
            </article>
            <article className="tour-stop">
              <div className="feature-copy">
                <div className="feature-figure" aria-hidden="true"><AvatarStage figure="connector" /></div>
                <h2>Find the<br />warm path.</h2>
                <p>Nobody is a cold email away. The atlas routes from your supervisor through shared papers to the person you want to reach, each hop scored by how real that working link is, each one backed by the paper that proves it.</p>
              </div>
            </article>
            <article className="tour-stop">
              <div className="feature-copy">
                <div className="feature-figure" aria-hidden="true"><AvatarStage figure="analyst" /></div>
                <h2>Know when<br />to reach out.</h2>
                <p>Researchers are approachable at moments: a student just graduated, they moved labs, they posted an opening, they are speaking in your city. Prospect watches for those moments and tells you approach now, soon, or wait, with the dated source for each.</p>
              </div>
            </article>
          </Globe>
        </section>
      </main>
      <TorontoFooter />
    </>
  );
}
