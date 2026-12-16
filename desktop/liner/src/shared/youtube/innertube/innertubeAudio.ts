import { InnertubeError, type InnertubeProfile } from "./innertubeClient";
import { PLAYBACK_PROFILES } from "./playbackProfiles";
import { log } from "@/shared/utils/logger";
import {
  resetWebRemixSession,
  resolveWebRemixAudioStream,
} from "./webRemixAudio";
import { resolveWithProfile } from "./profileAudio";
import { assertStreamReachable, isStreamRefused } from "./streamProbe";
import type { ResolvedAudioStream } from "./innertubeAudioFormats";

export type { ResolvedAudioStream } from "./innertubeAudioFormats";

export {
  ANDROID_VR_PROFILE,
  PLAYBACK_PROFILES,
  TV_PROFILE,
  VISIONOS_PROFILE,
} from "./playbackProfiles";

let lastWorkingProfile: InnertubeProfile | null = null;

export function resetPlaybackProfilePreference(): void {
  lastWorkingProfile = null;
  webRemixRetryAt = 0;
  webRemixFailures = 0;
}

function orderedProfiles(
  profiles: readonly InnertubeProfile[],
): readonly InnertubeProfile[] {
  if (!lastWorkingProfile || !profiles.includes(lastWorkingProfile))
    return profiles;
  return [
    lastWorkingProfile,
    ...profiles.filter((profile) => profile !== lastWorkingProfile),
  ];
}

const WEB_REMIX_COOLDOWN_MS = 5 * 60 * 1000;

const WEB_REMIX_ATTEMPTS = 2;
const WEB_REMIX_FAILURES_BEFORE_COOLDOWN = 3;

let webRemixRetryAt = 0;
let webRemixFailures = 0;
let lastWebRemixError = "";

async function resolveViaWebRemix(
  videoId: string,
  options: ResolveAudioOptions,
  failures: string[],
): Promise<ResolvedAudioStream | null> {
  for (let attempt = 0; attempt < WEB_REMIX_ATTEMPTS; attempt += 1) {
    try {
      const stream = await resolveWebRemixAudioStream(videoId, options);
      await assertStreamReachable(
        stream.url,
        stream.contentLength,
        options.signal,
      );
      webRemixFailures = 0;
      return stream;
    } catch (error) {
      if (options.signal?.aborted) throw error;
      resetWebRemixSession();
      const message = error instanceof Error ? error.message : String(error);
      lastWebRemixError = message;
      failures.push(`WEB_REMIX: ${message}`);
      log(
        "yellow",
        "playback",
        `WEB_REMIX attempt ${attempt + 1} failed: ${message}`,
      );
    }
  }
  webRemixFailures += 1;
  if (webRemixFailures >= WEB_REMIX_FAILURES_BEFORE_COOLDOWN) {
    webRemixRetryAt = Date.now() + WEB_REMIX_COOLDOWN_MS;
    webRemixFailures = 0;
    log(
      "yellow",
      "playback",
      "WEB_REMIX keeps failing, using app profiles for 5 min",
    );
  }
  return null;
}

export interface ResolveAudioOptions {
  signal?: AbortSignal;
  preferredCodec?: "opus" | "aac";
  profiles?: readonly InnertubeProfile[];
}

export function toVideoId(trackId: string): string | null {
  const videoId = trackId.replace(/^yt:/, "");
  return /^[a-zA-Z0-9_-]{11}$/.test(videoId) ? videoId : null;
}

/** start of the error message when googlevideo refused the stream of every profile */
export const STREAMS_REFUSED_MESSAGE =
  "YouTube refused every audio stream from this network";

export async function resolveDirectAudioStream(
  trackId: string,
  options: ResolveAudioOptions = {},
): Promise<ResolvedAudioStream> {
  const videoId = toVideoId(trackId);
  if (!videoId)
    throw new InnertubeError(`Track ${trackId} is not a YouTube video.`, 400);
  const failures: string[] = [];
  let profilesTried = 0;
  let profilesRefused = 0;
  const profiles = options.profiles ?? PLAYBACK_PROFILES;
  const resolveProfiles = async (): Promise<ResolvedAudioStream | null> => {
    for (const profile of orderedProfiles(profiles)) {
      profilesTried += 1;
      try {
        const stream = await resolveWithProfile(videoId, profile, options);
        lastWorkingProfile = profile;
        return stream;
      } catch (error) {
        if (options.signal?.aborted) throw error;
        if (isStreamRefused(error)) profilesRefused += 1;
        failures.push(
          `${profile.clientName}: ${error instanceof Error ? error.message : String(error)}`,
        );
      }
    }
    return null;
  };
  const webRemixAvailable = !options.profiles && Date.now() >= webRemixRetryAt;
  if (!options.profiles && !webRemixAvailable) {
    failures.push(`WEB_REMIX paused: ${lastWebRemixError}`);
  }

  if (webRemixAvailable && lastWorkingProfile) {
    // WEB_REMIX already failed on this network and an app profile works:
    // try that profile first instead of paying for WEB_REMIX again.
    const stream = await resolveProfiles();
    if (stream) return stream;
    const webStream = await resolveViaWebRemix(videoId, options, failures);
    if (webStream) {
      lastWorkingProfile = null;
      return webStream;
    }
  } else {
    if (webRemixAvailable) {
      const stream = await resolveViaWebRemix(videoId, options, failures);
      if (stream) {
        lastWorkingProfile = null;
        return stream;
      }
    }
    const stream = await resolveProfiles();
    if (stream) return stream;
  }
  if (profilesTried > 0 && profilesRefused === profilesTried)
    throw new InnertubeError(
      `${STREAMS_REFUSED_MESSAGE} (${failures.join("; ")}).`,
      403,
    );
  throw new InnertubeError(
    `Direct audio resolution failed (${failures.join("; ")}).`,
    502,
  );
}
