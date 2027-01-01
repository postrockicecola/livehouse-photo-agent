import { LandingGalleryMarquee } from "./LandingGalleryMarquee";

/** Bundled, already-public frames, so the strip is the same locally and on Vercel. */
const IMAGES = ["24", "14", "31", "59", "42", "30", "47-portrait", "41", "33", "17-portrait", "51", "13"].map((id) => ({
  path: `/showcase/covers/session-${id}.jpg`,
}));

/** Real frames from the archive: the workload the platform runs on. */
export function LandingPhotoStrip() {
  return (
    <div className="landing-gallery-stage pb-20 sm:pb-28">
      <LandingGalleryMarquee images={IMAGES} />
    </div>
  );
}
