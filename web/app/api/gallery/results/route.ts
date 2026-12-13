import { NextRequest, NextResponse } from "next/server";
import { loadFixture } from "@/lib/dataSource";
import { isReadOnlyGalleryDeploy, proxyGalleryApi } from "@/lib/galleryApiProxy";
import {
  paginateGalleryShowcase,
  type GalleryShowcaseFixture,
} from "@/lib/galleryShowcase";

export const dynamic = "force-dynamic";

export async function GET(req: NextRequest) {
  if (isReadOnlyGalleryDeploy()) {
    const fixture = loadFixture<GalleryShowcaseFixture>("gallery-showcase-results");
    const sp = req.nextUrl.searchParams;
    return NextResponse.json(
      paginateGalleryShowcase(fixture, {
        offset: Number(sp.get("offset") || 0),
        limit: Number(sp.get("limit") || 120),
        sort: sp.get("sort") || "overall",
      }),
    );
  }
  try {
    return await proxyGalleryApi(req, "api/gallery/results");
  } catch (e: unknown) {
    // Never substitute demo photos for a real session: surface the backend failure.
    const msg = e instanceof Error ? e.message : String(e);
    return NextResponse.json({ detail: `Gallery backend unreachable: ${msg}` }, { status: 502 });
  }
}
