<script lang="ts">
	import { getLectureSlideVideoTimeSeconds } from '#lib/utils/lecture-video.ts';
	let {
		src,
		onready = () => {},
		onerror = () => {},
		offsetMs,
		startOffsetMs,
		endOffsetMs,
		timelineMedia,
		paused
	}: {
		src: string;
		onready?: () => void;
		onerror?: () => void;
		offsetMs: number;
		startOffsetMs: number;
		endOffsetMs: number;
		timelineMedia: HTMLMediaElement | null;
		paused: boolean;
	} = $props();

	let video: HTMLVideoElement | null = $state(null);
	let videoDuration = $state(Infinity);

	let ready = false;

	function checkReady() {
		// A paused/hidden video may not deliver a compositor frame callback.
		// loadeddata/seeked with HAVE_CURRENT_DATA confirms a renderable frame.
		if (!video || ready || video.seeking || video.readyState < 2) return;
		ready = true;
		onready();
	}

	$effect(() => {
		if (!video) return;
		const localTimeSeconds = getLectureSlideVideoTimeSeconds(
			offsetMs,
			startOffsetMs,
			endOffsetMs,
			videoDuration
		);
		if (Math.abs(video.currentTime - localTimeSeconds) > 0.3) {
			video.currentTime = localTimeSeconds;
		}
		video.playbackRate = timelineMedia?.playbackRate ?? 1;
		if (
			localTimeSeconds >= videoDuration ||
			paused ||
			offsetMs < startOffsetMs ||
			offsetMs >= endOffsetMs
		) {
			video.pause();
		} else {
			void video.play().catch(() => {});
		}
	});
</script>

<video
	onloadedmetadata={() => {
		videoDuration = video && Number.isFinite(video.duration) ? video.duration : Infinity;
	}}
	onloadeddata={checkReady}
	onseeked={checkReady}
	{onerror}
	bind:this={video}
	{src}
	muted
	playsinline
	preload="auto"
	class="h-full w-full object-contain"
></video>
