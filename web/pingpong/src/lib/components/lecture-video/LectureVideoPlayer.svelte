<script lang="ts">
	import { lectureChatBreakOffset } from '#lib/utils/lecture-chat-break.ts';
	import {
		CaptionOutline,
		CaptionSolid,
		CheckOutline,
		CloseOutline,
		ArrowRightOutline,
		CogOutline,
		CompressOutline,
		ExpandOutline,
		LanguageOutline,
		MinusOutline,
		PauseSolid,
		PlaySolid,
		PlusOutline,
		RefreshOutline,
		VolumeDownSolid,
		VolumeUpSolid,
		VolumeMuteSolid
	} from 'flowbite-svelte-icons';
	import { browser } from '$app/env';
	import { isOpenAccessPage } from '#lib/stores/openAccess.ts';
	import LectureVideoControlButton from '#lib/components/lecture-video/LectureVideoControlButton.svelte';
	import {
		audioPlaylistSegmentIndexAtOffset,
		playAudioPlaylistSegment,
		isAudioPlaylistSegmentEndPause,
		shouldForwardDeferredAudioPlaylistPause,
		type AudioPlaylistSegment
	} from '#lib/utils/audio-playlist.ts';
	import SkipForwardIcon from '#lib/assets/icons/SkipForwardIcon.svelte';
	import SkipBackwardIcon from '#lib/assets/icons/SkipBackwardIcon.svelte';
	import { tick, type Snippet } from 'svelte';
	import { fade, fly, slide } from 'svelte/transition';
	import { prefersReducedMotion, Tween } from 'svelte/motion';
	import { cubicOut } from 'svelte/easing';

	function formatTime(ms: number): string {
		const totalSeconds = Math.floor(ms / 1000);
		const minutes = Math.floor(totalSeconds / 60);
		const seconds = totalSeconds % 60;
		return `${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`;
	}

	function clamp(value: number, min: number, max: number): number {
		return Math.min(Math.max(value, min), max);
	}

	type QuestionMarkerState = 'upcoming' | 'answered' | 'correct' | 'incorrect' | 'skipped';
	type KeyboardActionIndicator =
		'play' | 'pause' | 'mute' | 'unmute' | 'skipForward' | 'skipBackward';

	const SKIP_INTERVAL_MS = 15000;
	const PREVIEW_WIDTH = 224;
	const PREVIEW_VIDEO_IDLE_DEACTIVATE_MS = 3000;
	const QUESTION_PRESENTATION_CONTROLS_HIDE_MS = 2000;
	const PREVIEW_VIDEO_SEEK_TOLERANCE_S = 0.15;
	const PREVIEW_FRAME_REDRAW_EPSILON_S = 0.001;
	const VOLUME_SLIDER_PADDING_PX = 5;
	const VOLUME_SLIDER_TRACK_WIDTH_PX = 54;
	const VOLUME_SLIDER_EXPANDED_WIDTH_PX = 76;
	const MARKER_CLUSTER_THRESHOLD_PX = 28;
	const MARKER_CLUSTER_COLLAPSE_DELAY_MS = 120;
	const SEGMENT_END_PAUSE_DEFER_MS = 100;
	const OVERLAY_TEXT_SHADOW = 'text-shadow: rgb(0 0 0) 0 0 2px;';
	const CAPTIONS_PREFERENCE_STORAGE_KEY = 'pingpong:lecture-video:captions-enabled';
	const PLAYBACK_RATE_PREFERENCE_STORAGE_KEY = 'pingpong:lecture-lesson:playback-rate';
	const PLAYBACK_RATE_PRESETS = [0.25, 0.5, 1, 1.5, 2] as const;
	type PlaybackRatePolicy = { min: number; max: number; step: number };

	type QuestionMarker = {
		id: number;
		offsetMs: number;
		label: string;
		state: QuestionMarkerState;
	};

	type MarkerCluster = {
		key: string;
		markers: QuestionMarker[];
		centerPct: number;
	};

	function markerTickClass(state: QuestionMarkerState): string {
		switch (state) {
			case 'correct':
				return 'bg-emerald-400/90';
			case 'incorrect':
				return 'bg-rose-400/90';
			case 'answered':
				return 'bg-slate-300/90';
			case 'skipped':
				return 'bg-slate-300/90';
			default:
				return 'bg-amber-300/90';
		}
	}

	function shouldFadeMarker(markerId: number, state: QuestionMarkerState): boolean {
		if (!condensedMarkerMode || state !== 'upcoming') return false;
		if (condensedMarkerIds.length < 2) return false;
		return markerId === condensedMarkerIds[condensedMarkerIds.length - 1];
	}

	function markerStateLabel(state: QuestionMarkerState): string {
		switch (state) {
			case 'correct':
				return 'answered correctly';
			case 'incorrect':
				return 'answered incorrectly';
			case 'answered':
				return 'answered';
			case 'skipped':
				return 'skipped';
			default:
				return 'upcoming';
		}
	}

	let {
		src,
		captionsSrc = null,
		displayTitle = 'Lecture Video',
		startOffsetMs = 0,
		questionMarkers = [],
		subtitleText = null,
		subtitlesCollapsed = false,
		captionsVisible = $bindable(false),
		subtitlesExpanded = $bindable(false),
		disabled = false,
		manualPlaybackPrompt = false,
		allowFullSeek = false,
		maxSeekOffsetMs = null,
		activeQuestionIds = null,
		questionPresentationVersion = 0,
		furthestOffsetMs = null,
		videoElement = $bindable(null),
		previewVideoElement = $bindable(null),
		currentTimeMs = $bindable(0),
		paused = $bindable(true),
		endedPlayback = $bindable(false),
		effectiveVolume = $bindable(1),
		playbackRate = $bindable(1),
		playbackRateMin = null,
		playbackRateMax = null,
		playbackRateStep = null,
		mediaAspectRatio = $bindable(null),
		ontimeupdate,
		onseek,
		onended,
		onsegmentended,
		oncanplay,
		onplay,
		onpause,
		onerror,
		onquestionclick,
		onmanualplayrequest,
		mediaKind = 'video',
		audioSegments = [],
		durationMsOverride = null,
		visualQuestionBoundaryMs = null,
		visual = undefined,
		fullscreenTarget = null,
		hostFullscreen = null,
		landscape = false,
		actions = undefined,
		actionsPinned = false,
		languages = [],
		languageCode = null,
		onlanguagechange
	}: {
		src: string;
		captionsSrc?: string | null;
		displayTitle?: string;
		startOffsetMs?: number;
		questionMarkers?: QuestionMarker[];
		subtitleText?: string | null;
		subtitlesCollapsed?: boolean;
		captionsVisible?: boolean;
		subtitlesExpanded?: boolean;
		disabled?: boolean;
		manualPlaybackPrompt?: boolean;
		allowFullSeek?: boolean;
		maxSeekOffsetMs?: number | null;
		activeQuestionIds?: number[] | null;
		questionPresentationVersion?: number;
		furthestOffsetMs?: number | null;
		videoElement?: HTMLMediaElement | null;
		previewVideoElement?: HTMLVideoElement | null;
		currentTimeMs?: number;
		paused?: boolean;
		endedPlayback?: boolean;
		effectiveVolume?: number;
		playbackRate?: number;
		playbackRateMin?: number | null;
		playbackRateMax?: number | null;
		playbackRateStep?: number | null;
		mediaAspectRatio?: number | null;
		ontimeupdate?: () => void;
		onseek?: (toOffsetMs: number, fromOffsetMs: number) => void;
		onended?: () => void;
		onsegmentended?: (offsetMs: number) => boolean;
		oncanplay?: () => void;
		onplay?: () => void;
		onpause?: () => void;
		onerror?: (e: Event) => void;
		onquestionclick?: (markerId: number) => void;
		onmanualplayrequest?: () => void;
		languages?: { code: string; name: string }[];
		languageCode?: string | null;
		onlanguagechange?: (languageCode: string) => void;
		mediaKind?: 'video' | 'audio';
		audioSegments?: AudioPlaylistSegment[];
		durationMsOverride?: number | null;
		visualQuestionBoundaryMs?: number | null;
		visual?: Snippet<[number, boolean, HTMLMediaElement | null, number | null, number]>;
		fullscreenTarget?: HTMLElement | null;
		hostFullscreen?: { active: boolean; toggle: () => void } | null;
		landscape?: boolean;
		actions?: Snippet;
		actionsPinned?: boolean;
	} = $props();

	let showControls = $state(false);
	let hideTimeout: ReturnType<typeof setTimeout> | null = $state(null);
	let durationMs = $state(0);
	let hoveringLockedSeek = $state(false);
	let pointerInsidePlayer = $state(false);
	let touchPress: { controlsWereVisible: boolean } | null = null;
	let startedPlaybackOnce = $state(false);
	let condensedMarkerMode = $state(false);
	let condensedMarkerIds: number[] = $state([]);
	let showRemainingTime = $state(false);
	let volume = $state(1);
	let muted = $state(false);
	let volumeBeforeMute = $state(1);
	let showVolumeSlider = $state(false);
	let volumeHideTimeout: ReturnType<typeof setTimeout> | null = $state(null);
	let draggingVolume = $state(false);
	let draggingSeek = $state(false);
	let dragStartOffsetMs: number | null = $state(null);
	let dragPreviewOffsetMs: number | null = $state(null);
	let seekPreviewVisible = $state(false);
	let previewVideoActivated = $state(false);
	let seekPreviewOffsetMs = $state(0);
	let seekPreviewX = $state(0);
	let trackWidth = $state(0);
	let previewVideoReady = $state(false);
	let previewVideoFrameReady = $state(false);
	let lastCapturedPreviewFrameTimeS: number | null = $state(null);
	let snapshotCanvasHasFrame = $state(false);
	let lastPreviewVideoSrc: string | undefined = undefined;
	let lastMainVideoSrc: string | undefined = undefined;
	let keyboardActionIndicator: KeyboardActionIndicator | null = $state(null);
	let keyboardActionIndicatorTimeout: ReturnType<typeof setTimeout> | null = $state(null);
	let keyboardActionOverlayMounted = $state(false);
	let keyboardActionOverlayVisible = $state(false);
	let keyboardActionOverlayFresh = $state(false);
	let keyboardActionOverlayFreshTimeout: ReturnType<typeof setTimeout> | null = $state(null);
	let keyboardActionOverlayUnmountTimeout: ReturnType<typeof setTimeout> | null = $state(null);
	let mediaSessionRefreshTimeout: ReturnType<typeof setTimeout> | null = $state(null);
	let previewVideoDeactivateTimeout: ReturnType<typeof setTimeout> | null = $state(null);
	let questionPresentationHideTimeout: ReturnType<typeof setTimeout> | null = $state(null);
	let snapshotCanvasElement: HTMLCanvasElement | null = $state(null);
	let playerContainerElement: HTMLDivElement | null = $state(null);
	let activeClusterKey: string | null = $state(null);
	let clusterCollapseTimeout: ReturnType<typeof setTimeout> | null = $state(null);
	let playbackCompleted = $state(false);
	let captionsEnabled = $state(false);
	let showPlaybackSpeedMenu = $state(false);
	let playbackRatePreferenceLoaded = $state(false);
	let playbackRateDirection: 1 | -1 = $state(1);
	const sliderPlaybackRate = new Tween(1, { duration: 0 });
	let captionsTrackElement: HTMLTrackElement | null = $state(null);
	let activeAudioSegmentIndex = $state(0);
	let pendingSegmentLocalOffsetMs: number | null = null;
	let pendingPlayAfterSegmentLoad = false;
	let suppressSegmentPauseEvent = false;
	let suppressSegmentPlayEvent = false;
	let deferredSegmentEndPause = false;
	let deferredSegmentPauseTimeout: ReturnType<typeof setTimeout> | null = null;
	let initialMediaPositionApplied = false;
	let lastAudioPlaylistIdentity: string | null = null;
	let playbackSpeedButtonElement: HTMLButtonElement | null = $state(null);
	let playbackSpeedMenuElement: HTMLDivElement | null = $state(null);
	let activeCaptionLines: string[] = $state([]);
	let isNativeFullscreen = $state(false);
	let isFullscreen = $derived(hostFullscreen?.active ?? isNativeFullscreen);
	let isFullscreenSupported = $derived(
		hostFullscreen !== null ||
			(browser &&
				document.fullscreenEnabled &&
				fullscreenTarget !== null &&
				'requestFullscreen' in fullscreenTarget)
	);

	let playbackRatePolicy: PlaybackRatePolicy | null = $derived.by(() => {
		if (
			playbackRateMin == null ||
			playbackRateMax == null ||
			playbackRateStep == null ||
			!Number.isFinite(playbackRateMin) ||
			!Number.isFinite(playbackRateMax) ||
			!Number.isFinite(playbackRateStep) ||
			playbackRateMin <= 0 ||
			playbackRateMax < playbackRateMin ||
			playbackRateStep <= 0
		) {
			return null;
		}
		return { min: playbackRateMin, max: playbackRateMax, step: playbackRateStep };
	});
	let hasAudioPlaylist = $derived(mediaKind === 'audio' && audioSegments.length > 0);
	let activeAudioSegment = $derived(
		hasAudioPlaylist ? (audioSegments[activeAudioSegmentIndex] ?? audioSegments[0]) : null
	);
	let mainMediaSrc = $derived(activeAudioSegment?.src ?? src);
	let timelineMediaBaseOffsetMs = $derived(activeAudioSegment?.startOffsetMs ?? 0);
	let playbackRatePresets = $derived(
		playbackRatePolicy ? PLAYBACK_RATE_PRESETS.filter((rate) => isSupportedPlaybackRate(rate)) : []
	);

	// Non-reactive: tracks the last shown question without retriggering the effect.
	let lastQuestionPresentationKey: string | null = null;
	let lastCaptionsSrc: string | null = null;

	function getStoredCaptionsPreference(): boolean {
		if (typeof localStorage === 'undefined') return true;
		try {
			const storedPreference = localStorage.getItem(CAPTIONS_PREFERENCE_STORAGE_KEY);
			if (storedPreference == null) return true;
			return storedPreference === 'true';
		} catch {
			return true;
		}
	}

	function storeCaptionsPreference(enabled: boolean) {
		if (typeof localStorage === 'undefined') return;
		try {
			localStorage.setItem(CAPTIONS_PREFERENCE_STORAGE_KEY, String(enabled));
		} catch {
			// Ignore blocked or full browser storage; caption toggles should still work.
		}
	}

	function isSupportedPlaybackRate(rate: number): boolean {
		const policy = playbackRatePolicy;
		if (!policy || !Number.isFinite(rate) || rate < policy.min || rate > policy.max) {
			return false;
		}
		const stepsFromMinimum = (rate - policy.min) / policy.step;
		return Math.abs(stepsFromMinimum - Math.round(stepsFromMinimum)) < 0.000001;
	}

	function normalizePlaybackRate(rate: number): number {
		const policy = playbackRatePolicy;
		if (!policy) return 1;
		const clampedRate = clamp(rate, policy.min, policy.max);
		const stepsFromMinimum = Math.round((clampedRate - policy.min) / policy.step);
		return Number((policy.min + stepsFromMinimum * policy.step).toFixed(2));
	}

	function formatPlaybackRateNumber(rate: number): string {
		return rate.toFixed(2);
	}

	function formatPlaybackRate(rate: number): string {
		return `${formatPlaybackRateNumber(rate)}×`;
	}

	function getStoredPlaybackRate(): number {
		if (typeof localStorage === 'undefined') return 1;
		try {
			const storedRate = Number(localStorage.getItem(PLAYBACK_RATE_PREFERENCE_STORAGE_KEY));
			return isSupportedPlaybackRate(storedRate) ? storedRate : 1;
		} catch {
			return 1;
		}
	}

	function storePlaybackRate(rate: number) {
		if (typeof localStorage === 'undefined') return;
		try {
			localStorage.setItem(PLAYBACK_RATE_PREFERENCE_STORAGE_KEY, String(rate));
		} catch {
			// Ignore blocked or full browser storage; playback speed should still work.
		}
	}

	function setPlaybackRate(rate: number, { animateSlider = false } = {}) {
		if (!playbackRatePolicy || !Number.isFinite(rate)) return;
		const normalizedRate = normalizePlaybackRate(rate);
		if (normalizedRate !== playbackRate) {
			playbackRateDirection = normalizedRate > playbackRate ? 1 : -1;
		}
		playbackRate = normalizedRate;
		void sliderPlaybackRate.set(
			normalizedRate,
			animateSlider ? { duration: 250, easing: cubicOut } : { duration: 0 }
		);
		if (videoElement) {
			videoElement.defaultPlaybackRate = normalizedRate;
			videoElement.playbackRate = normalizedRate;
		}
		storePlaybackRate(normalizedRate);
		syncMediaSessionPositionState();
	}

	function adjustPlaybackRate(direction: -1 | 1) {
		if (!playbackRatePolicy) return;
		setPlaybackRate(playbackRate + direction * playbackRatePolicy.step);
	}

	function closePlaybackSpeedMenu({ restoreFocus = false } = {}) {
		if (!showPlaybackSpeedMenu) return;
		showPlaybackSpeedMenu = false;
		if (restoreFocus) playbackSpeedButtonElement?.focus();
		scheduleHide();
	}

	function togglePlaybackSpeedMenu() {
		showPlaybackSpeedMenu = !showPlaybackSpeedMenu;
		showControls = true;
		if (hideTimeout) {
			clearTimeout(hideTimeout);
			hideTimeout = null;
		}
		if (!showPlaybackSpeedMenu) scheduleHide();
	}

	function handlePlaybackSpeedMenuKeydown(event: KeyboardEvent) {
		event.stopPropagation();
		if (event.key !== 'Escape') return;
		event.preventDefault();
		closePlaybackSpeedMenu({ restoreFocus: true });
	}

	let effectiveOffsetMs = $derived(
		draggingSeek ? (dragPreviewOffsetMs ?? currentTimeMs) : currentTimeMs
	);
	let progress = $derived(durationMs > 0 ? (effectiveOffsetMs / durationMs) * 100 : 0);

	let unboundedSeekLimitOffsetMs = $derived(
		allowFullSeek && durationMs > 0 ? durationMs : Math.max(currentTimeMs, furthestOffsetMs ?? 0)
	);

	let seekLimitOffsetMs = $derived(
		maxSeekOffsetMs == null
			? unboundedSeekLimitOffsetMs
			: Math.min(unboundedSeekLimitOffsetMs, maxSeekOffsetMs)
	);

	let seekLimitProgress = $derived(
		durationMs > 0 ? Math.min((seekLimitOffsetMs / durationMs) * 100, 100) : 0
	);

	let computedEndedPlayback = $derived(playbackCompleted);
	$effect(() => {
		endedPlayback = computedEndedPlayback;
	});
	let questionPendingControls = $derived(Boolean(activeQuestionIds?.length));

	let questionPresentationKey = $derived(
		activeQuestionIds?.[0] == null ? null : `${activeQuestionIds[0]}:${questionPresentationVersion}`
	);

	let visibleControls = $derived(
		!manualPlaybackPrompt &&
			(!disabled || questionPendingControls) &&
			(endedPlayback || (!startedPlaybackOnce && !questionPendingControls) || showControls)
	);

	let visibleMarkers = $derived(
		condensedMarkerMode && condensedMarkerIds.length > 0
			? questionMarkers.filter((m) => condensedMarkerIds.includes(m.id))
			: questionMarkers
	);
	let markerNumberById: Map<number, number> = $derived.by(
		() => new Map(questionMarkers.map((marker, index) => [marker.id, index + 1]))
	);
	let markerClusters: MarkerCluster[] = $derived.by(() => {
		if (durationMs <= 0 || trackWidth <= 0 || visibleMarkers.length === 0) return [];
		const sorted = [...visibleMarkers].sort((a, b) => a.offsetMs - b.offsetMs);
		const clusters: MarkerCluster[] = [];
		for (const marker of sorted) {
			const pct = clamp((marker.offsetMs / durationMs) * 100, 0, 100);
			const px = (pct / 100) * trackWidth;
			const last = clusters[clusters.length - 1];
			if (last) {
				const lastMarker = last.markers[last.markers.length - 1];
				const lastMarkerPct = clamp((lastMarker.offsetMs / durationMs) * 100, 0, 100);
				const lastMarkerPx = (lastMarkerPct / 100) * trackWidth;
				if (Math.abs(px - lastMarkerPx) < MARKER_CLUSTER_THRESHOLD_PX) {
					last.markers.push(marker);

					const sumPct = last.markers.reduce(
						(s, m) => s + clamp((m.offsetMs / durationMs) * 100, 0, 100),
						0
					);

					last.centerPct = sumPct / last.markers.length;
					last.key = last.markers.map((m) => m.id).join('-');
					continue;
				}
			}
			clusters.push({ key: String(marker.id), markers: [marker], centerPct: pct });
		}
		return clusters;
	});
	let seekBarActive = $derived(seekPreviewVisible || draggingSeek);
	let knowledgeChecksVisible = $derived(
		!manualPlaybackPrompt && !seekBarActive && !showPlaybackSpeedMenu
	);
	let previewVideoSrc = $derived(mediaKind === 'video' && previewVideoActivated ? src : undefined);
	let previewVideoPreload: 'auto' | 'metadata' = $derived(
		previewVideoActivated ? 'auto' : 'metadata'
	);
	let previewDisplayOffsetMs = $derived(dragPreviewOffsetMs ?? seekPreviewOffsetMs ?? 0);
	let previewTimeText = $derived(formatTime(previewDisplayOffsetMs));
	let hoverPercent = $derived(durationMs > 0 ? (previewDisplayOffsetMs / durationMs) * 100 : 0);
	let clampedPreviewX = $derived(
		clamp(seekPreviewX, PREVIEW_WIDTH / 2, trackWidth - PREVIEW_WIDTH / 2)
	);

	let displayedOffsetMs = $derived(
		startedPlaybackOnce ? effectiveOffsetMs : Math.max(effectiveOffsetMs, startOffsetMs)
	);

	let timeReadoutText = $derived(
		durationMs > 0
			? showRemainingTime
				? `-${formatTime(durationMs - displayedOffsetMs)} / ${formatTime(durationMs)}`
				: `${formatTime(displayedOffsetMs)} / ${formatTime(durationMs)}`
			: '--:-- / --:--'
	);
	let titleText = $derived(displayTitle.trim() || 'Lecture Video');
	let measuredMediaAspectRatio = $derived(
		mediaAspectRatio && Number.isFinite(mediaAspectRatio) && mediaAspectRatio > 0
			? mediaAspectRatio
			: null
	);
	let questionControlsLocked = $derived(
		questionPendingControls && maxSeekOffsetMs == null && !allowFullSeek
	);
	let captionsAvailable = $derived(Boolean(captionsSrc));
	let languageSwitchAvailable = $derived(
		languages.length > 1 && languageCode != null && !!onlanguagechange && !questionControlsLocked
	);
	let captionsShown = $derived(captionsAvailable && captionsEnabled);
	let customCaptionsVisible = $derived(
		startedPlaybackOnce && captionsShown && subtitleText == null
	);
	// Intro/outro narration text is spoken audio, so it follows the captions toggle too.
	let subtitlesVisible = $derived(
		(captionsShown && subtitleText != null) || (customCaptionsVisible && !subtitlesCollapsed)
	);

	$effect(() => {
		captionsVisible = subtitlesVisible;
		if (!subtitlesVisible) {
			subtitlesExpanded = false;
		}
	});
	let activeCaptionText = $derived(activeCaptionLines.join(' '));
	let balancedCaptionLines = $derived(balanceCaptionLines(activeCaptionText));

	function balanceCaptionLines(text: string): string[] {
		const normalizedText = text.replace(/\s+/g, ' ').trim();
		if (normalizedText.length <= 48) return normalizedText ? [normalizedText] : [];

		const words = normalizedText.split(' ');
		if (words.length < 4) return [normalizedText];

		let bestSplitIndex = 1;
		let bestScore = Number.POSITIVE_INFINITY;
		for (let splitIndex = 1; splitIndex < words.length; splitIndex += 1) {
			const firstLine = words.slice(0, splitIndex).join(' ');
			const secondLine = words.slice(splitIndex).join(' ');
			const balanceScore = Math.abs(firstLine.length - secondLine.length);
			const orphanPenalty = Math.min(firstLine.length, secondLine.length) < 16 ? 40 : 0;
			const score = balanceScore + orphanPenalty;
			if (score < bestScore) {
				bestScore = score;
				bestSplitIndex = splitIndex;
			}
		}

		return [words.slice(0, bestSplitIndex).join(' '), words.slice(bestSplitIndex).join(' ')];
	}

	function markerDisplayLabel(marker: QuestionMarker): string {
		const markerNumber = markerNumberById.get(marker.id);
		return markerNumber ? `${marker.label} ${markerNumber}` : marker.label;
	}

	function markerAriaLabel(marker: QuestionMarker): string {
		return `${markerDisplayLabel(marker)} - ${markerStateLabel(marker.state)}`;
	}

	function clearClusterCollapseTimeout() {
		if (clusterCollapseTimeout) {
			clearTimeout(clusterCollapseTimeout);
			clusterCollapseTimeout = null;
		}
	}

	function activateCluster(clusterKey: string) {
		clearClusterCollapseTimeout();
		activeClusterKey = clusterKey;
	}

	function scheduleClusterCollapse(clusterKey: string) {
		clearClusterCollapseTimeout();
		clusterCollapseTimeout = setTimeout(() => {
			if (activeClusterKey === clusterKey) activeClusterKey = null;
			clusterCollapseTimeout = null;
		}, MARKER_CLUSTER_COLLAPSE_DELAY_MS);
	}

	function toggleClusterExpansion(clusterKey: string) {
		clearClusterCollapseTimeout();
		activeClusterKey = activeClusterKey === clusterKey ? null : clusterKey;
	}

	function handleClusterFocusOut(event: FocusEvent, clusterKey: string) {
		const container = event.currentTarget;
		if (!(container instanceof HTMLDivElement)) return;
		if (event.relatedTarget instanceof Node && container.contains(event.relatedTarget)) return;
		scheduleClusterCollapse(clusterKey);
	}

	function syncMediaSessionPositionState() {
		if (typeof navigator === 'undefined' || !('mediaSession' in navigator) || !videoElement) {
			return;
		}
		if (!(durationMs > 0)) {
			return;
		}

		const durationSeconds = durationMs / 1000;
		const positionSeconds = Math.min(Math.max(currentTimeMs / 1000, 0), durationSeconds);

		try {
			navigator.mediaSession.setPositionState({
				duration: durationSeconds,
				playbackRate: videoElement.playbackRate || 1,
				position: positionSeconds
			});
		} catch {
			// Ignore browsers that partially expose MediaSession without position state support.
		}
	}

	function getCaptionTextTrack(): TextTrack | null {
		if (captionsTrackElement?.track) return captionsTrackElement.track;
		if (!videoElement?.textTracks) return null;
		for (const track of Array.from(videoElement.textTracks)) {
			if (track.kind === 'captions') return track;
		}
		return null;
	}

	export function getChatBreakOffset(positionMs: number): number | null {
		const cues = Array.from(getCaptionTextTrack()?.cues ?? []);
		return lectureChatBreakOffset(positionMs, cues);
	}

	function syncCaptionTrackMode() {
		const track = getCaptionTextTrack();
		if (!track) return;
		// Load timing cues even when visible captions are turned off.
		track.mode = captionsAvailable ? 'hidden' : 'disabled';
		track.oncuechange = syncActiveCaptionLines;
		syncActiveCaptionLines();
	}

	function cueText(cue: TextTrackCue): string | null {
		if (typeof VTTCue !== 'undefined' && cue instanceof VTTCue) {
			return cue.text.trim();
		}
		const maybeText = (cue as TextTrackCue & { text?: string }).text;
		return typeof maybeText === 'string' ? maybeText.trim() : null;
	}

	function syncActiveCaptionLines() {
		const track = getCaptionTextTrack();
		if (!track || !captionsAvailable || !captionsEnabled) {
			activeCaptionLines = [];
			return;
		}

		const cues = hasAudioPlaylist
			? Array.from(track.cues ?? []).filter(
					(cue) =>
						currentTimeMs / 1000 >= cue.startTime &&
						currentTimeMs / 1000 < cue.endTime &&
						(!activeAudioSegment || cue.startTime < activeAudioSegment.endOffsetMs / 1000)
				)
			: Array.from(track.activeCues ?? []);
		const lines = cues.map(cueText).filter((text): text is string => Boolean(text));
		if (lines.join('\n') !== activeCaptionLines.join('\n')) {
			activeCaptionLines = lines;
		}
	}

	function toggleCaptions() {
		if (!captionsAvailable) return;
		captionsEnabled = !captionsEnabled;
		storeCaptionsPreference(captionsEnabled);
		syncCaptionTrackMode();
	}

	function toggleFullscreen() {
		if (hostFullscreen) {
			hostFullscreen.toggle();
			return;
		}
		if (!isFullscreenSupported || typeof document === 'undefined' || !fullscreenTarget) return;

		// check this rather than `isFullscreen` because `document.fullscreenElement` is
		// closer to the source of truth, whereas `isFullscreen` is used just to track
		// this state for reactive rendering
		if (document.fullscreenElement === fullscreenTarget) {
			void document.exitFullscreen().catch(() => {});
		} else {
			void fullscreenTarget.requestFullscreen().catch(() => {});
		}
	}

	function syncMediaSessionState() {
		if (typeof navigator === 'undefined' || !('mediaSession' in navigator)) {
			return;
		}

		try {
			navigator.mediaSession.playbackState = videoElement
				? paused
					? 'paused'
					: 'playing'
				: 'none';
		} catch {
			// Ignore unsupported playbackState assignments.
		}

		syncMediaSessionPositionState();
	}

	function forceMediaSessionUiRefresh() {
		if (typeof navigator === 'undefined' || !('mediaSession' in navigator)) return;

		const originalState = videoElement ? (paused ? 'paused' : 'playing') : 'none';
		if (originalState === 'none') return;

		const transientState = originalState === 'playing' ? 'paused' : 'playing';

		if (mediaSessionRefreshTimeout) {
			clearTimeout(mediaSessionRefreshTimeout);
			mediaSessionRefreshTimeout = null;
		}

		try {
			navigator.mediaSession.playbackState = transientState;
		} catch {
			return;
		}

		mediaSessionRefreshTimeout = setTimeout(() => {
			try {
				navigator.mediaSession.playbackState = originalState;
			} catch {
				// Ignore unsupported playbackState assignments.
			}
			syncMediaSessionPositionState();
			mediaSessionRefreshTimeout = null;
		}, 0);
	}

	$effect(() => {
		const audioPlaylistIdentity = hasAudioPlaylist
			? audioSegments
					.map(
						(segment) =>
							`${segment.src}:${segment.startOffsetMs}:${segment.endOffsetMs}:${segment.durationMs}`
					)
					.join('|')
			: `single:${src}`;
		if (audioPlaylistIdentity === lastAudioPlaylistIdentity) return;

		lastAudioPlaylistIdentity = audioPlaylistIdentity;
		activeAudioSegmentIndex = 0;
		pendingSegmentLocalOffsetMs = null;
		pendingPlayAfterSegmentLoad = false;
		suppressSegmentPauseEvent = false;
		suppressSegmentPlayEvent = false;
		deferredSegmentEndPause = false;
		if (deferredSegmentPauseTimeout) {
			clearTimeout(deferredSegmentPauseTimeout);
			deferredSegmentPauseTimeout = null;
		}
		initialMediaPositionApplied = false;
	});

	$effect(() => {
		if (!seekPreviewVisible) return;
		syncPreviewVideo();
	});

	$effect(() => {
		if (mainMediaSrc !== lastMainVideoSrc) {
			clearPreviewVideoDeactivateTimeout();
			previewVideoActivated = false;
			previewVideoReady = false;
			previewVideoFrameReady = false;
			lastCapturedPreviewFrameTimeS = null;
			clearSnapshotCanvas();
			lastPreviewVideoSrc = undefined;
			lastMainVideoSrc = mainMediaSrc;
		}
	});

	$effect(() => {
		if (!browser || playbackRatePreferenceLoaded || !playbackRatePolicy) return;
		playbackRatePreferenceLoaded = true;
		setPlaybackRate(getStoredPlaybackRate());
	});

	$effect(() => {
		if (!videoElement || !isSupportedPlaybackRate(playbackRate)) return;
		if (videoElement.defaultPlaybackRate !== playbackRate) {
			videoElement.defaultPlaybackRate = playbackRate;
		}
		if (videoElement.playbackRate !== playbackRate) {
			videoElement.playbackRate = playbackRate;
		}
	});

	$effect(() => {
		if (captionsSrc !== lastCaptionsSrc) {
			lastCaptionsSrc = captionsSrc;
			captionsEnabled = captionsSrc ? getStoredCaptionsPreference() : false;
			activeCaptionLines = [];
		}
		syncCaptionTrackMode();
	});

	$effect(() => {
		if (previewVideoSrc !== lastPreviewVideoSrc) {
			previewVideoReady = false;
			previewVideoFrameReady = false;
			lastCapturedPreviewFrameTimeS = null;
			lastPreviewVideoSrc = previewVideoSrc;
		}
	});

	$effect(() => {
		if (questionPendingControls) {
			showPlaybackSpeedMenu = false;
			if (questionPresentationKey !== lastQuestionPresentationKey) {
				lastQuestionPresentationKey = questionPresentationKey;
				showControls = true;
				if (!disabled) {
					scheduleQuestionPresentationHide();
				}
			}
			if (disabled) {
				clearQuestionPresentationHideTimeout();
			} else if (
				showControls &&
				!questionPresentationHideTimeout &&
				!pointerInsidePlayer &&
				!draggingSeek &&
				!draggingVolume &&
				!seekPreviewVisible
			) {
				scheduleQuestionPresentationHide();
			}
			showVolumeSlider = false;
			condensedMarkerMode = true;
			condensedMarkerIds = [...activeQuestionIds!];
			return;
		}
		lastQuestionPresentationKey = null;
		clearQuestionPresentationHideTimeout();
		if (!visibleControls) {
			condensedMarkerMode = false;
			condensedMarkerIds = [];
		}
	});

	$effect(() => {
		if (!knowledgeChecksVisible) {
			clearClusterCollapseTimeout();
			activeClusterKey = null;
		}
	});

	$effect(() => {
		if (!showPlaybackSpeedMenu || typeof document === 'undefined') return;

		const handlePointerDown = (event: PointerEvent) => {
			const target = event.target;
			if (!(target instanceof Node)) return;
			if (
				playbackSpeedMenuElement?.contains(target) ||
				playbackSpeedButtonElement?.contains(target)
			) {
				return;
			}
			closePlaybackSpeedMenu();
		};

		document.addEventListener('pointerdown', handlePointerDown);
		return () => document.removeEventListener('pointerdown', handlePointerDown);
	});

	$effect(() => {
		if (activeClusterKey && !markerClusters.some((cluster) => cluster.key === activeClusterKey)) {
			activeClusterKey = null;
		}
	});

	$effect(() => {
		syncActiveCaptionLines();
	});

	$effect(() => {
		if (typeof document === 'undefined') return;
		const onFullscreenChange = () => {
			isNativeFullscreen = document.fullscreenElement === fullscreenTarget;
		};
		document.addEventListener('fullscreenchange', onFullscreenChange);
		return () => document.removeEventListener('fullscreenchange', onFullscreenChange);
	});

	$effect(() => () => clearClusterCollapseTimeout());
	$effect(() => () => {
		if (hideTimeout) {
			clearTimeout(hideTimeout);
		}
		clearQuestionPresentationHideTimeout();
	});

	$effect(() => {
		if (typeof navigator === 'undefined' || !('mediaSession' in navigator)) {
			return;
		}

		const mediaSession = navigator.mediaSession;
		const setActionHandler = (
			action:
				| 'play'
				| 'pause'
				| 'seekbackward'
				| 'seekforward'
				| 'seekto'
				| 'previoustrack'
				| 'nexttrack',
			handler: MediaSessionActionHandler | null
		) => {
			try {
				mediaSession.setActionHandler(action, handler);
			} catch {
				// Ignore unsupported media session actions.
			}
		};

		setActionHandler('play', () => {
			if (!videoElement || disabled || !videoElement.paused) return;
			if (endedPlayback) {
				setMainVideoCurrentTime(0);
			}
			void play().catch(() => {});
		});
		setActionHandler('pause', () => {
			if (!videoElement || videoElement.paused) return;
			videoElement.pause();
		});
		setActionHandler('seekbackward', () => {
			syncMediaSessionPositionState();
			forceMediaSessionUiRefresh();
		});
		setActionHandler('seekforward', () => {
			syncMediaSessionPositionState();
			forceMediaSessionUiRefresh();
		});
		setActionHandler('seekto', () => {
			syncMediaSessionPositionState();
			forceMediaSessionUiRefresh();
		});
		setActionHandler('previoustrack', () => {});
		setActionHandler('nexttrack', () => {});

		return () => {
			setActionHandler('play', null);
			setActionHandler('pause', null);
			setActionHandler('seekbackward', null);
			setActionHandler('seekforward', null);
			setActionHandler('seekto', null);
			setActionHandler('previoustrack', null);
			setActionHandler('nexttrack', null);
		};
	});

	function audioSegmentIndexAtOffset(offsetMs: number): number {
		return hasAudioPlaylist ? audioPlaylistSegmentIndexAtOffset(audioSegments, offsetMs) : -1;
	}

	function globalMediaOffsetMs(): number {
		if (!videoElement) return currentTimeMs;
		if (!activeAudioSegment) return videoElement.currentTime * 1000;
		return clamp(
			activeAudioSegment.startOffsetMs + videoElement.currentTime * 1000,
			activeAudioSegment.startOffsetMs,
			activeAudioSegment.endOffsetMs
		);
	}

	function switchAudioSegment(
		segmentIndex: number,
		localOffsetMs: number,
		{ resumePlayback = false }: { resumePlayback?: boolean } = {}
	) {
		if (!videoElement) return;
		const segment = audioSegments[segmentIndex];
		if (!segment) return;

		pendingSegmentLocalOffsetMs = clamp(
			localOffsetMs,
			0,
			segment.endOffsetMs - segment.startOffsetMs
		);
		pendingPlayAfterSegmentLoad = resumePlayback;
		suppressSegmentPauseEvent = !videoElement.paused;
		suppressSegmentPlayEvent = resumePlayback;
		activeAudioSegmentIndex = segmentIndex;
	}

	export async function play(): Promise<void> {
		const media = videoElement;
		if (!media) throw new Error('The lecture player is unavailable.');
		await playAudioPlaylistSegment({
			media,
			segments: hasAudioPlaylist ? audioSegments : [],
			segmentIndex: activeAudioSegmentIndex,
			pendingSeek: hasAudioPlaylist && pendingSegmentLocalOffsetMs != null,
			loadSegment: async (segmentIndex) => {
				if (segmentIndex !== activeAudioSegmentIndex) {
					switchAudioSegment(segmentIndex, 0);
				}
				// Apply the selected source before play() can restart the ended clip.
				await tick();
				media.load();
			}
		});
	}

	export function setPlaybackPosition(offsetMs: number) {
		if (!videoElement) return;
		if (!hasAudioPlaylist) {
			videoElement.currentTime = offsetMs / 1000;
			currentTimeMs = offsetMs;
			playbackCompleted = false;
			syncMediaSessionPositionState();
			return;
		}

		const segmentIndex = audioSegmentIndexAtOffset(offsetMs);
		const segment = audioSegments[segmentIndex];
		if (!segment) return;
		const boundedOffsetMs = clamp(offsetMs, segment.startOffsetMs, segment.endOffsetMs);
		const localOffsetMs = boundedOffsetMs - segment.startOffsetMs;
		const resumePlayback = !videoElement.paused && !videoElement.ended;
		currentTimeMs = boundedOffsetMs;
		playbackCompleted = false;

		if (segmentIndex !== activeAudioSegmentIndex) {
			switchAudioSegment(segmentIndex, localOffsetMs, { resumePlayback });
		} else if (videoElement.readyState >= HTMLMediaElement.HAVE_METADATA) {
			videoElement.currentTime = localOffsetMs / 1000;
		} else {
			pendingSegmentLocalOffsetMs = localOffsetMs;
		}
		syncMediaSessionPositionState();
	}

	function handleTimeUpdate() {
		if (videoElement) {
			currentTimeMs = globalMediaOffsetMs();
			paused = videoElement.paused;
			playbackCompleted =
				hasAudioPlaylist && activeAudioSegmentIndex < audioSegments.length - 1
					? false
					: videoElement.ended;
		}
		syncMediaSessionState();
		syncActiveCaptionLines();
		ontimeupdate?.();
	}

	function setMainVideoCurrentTime(offsetMs: number) {
		setPlaybackPosition(offsetMs);
	}

	function handleLoadedMetadata() {
		if (
			videoElement instanceof HTMLVideoElement &&
			videoElement.videoWidth > 0 &&
			videoElement.videoHeight > 0
		) {
			mediaAspectRatio = videoElement.videoWidth / videoElement.videoHeight;
		}
		if (!videoElement) return;
		if (!initialMediaPositionApplied) {
			initialMediaPositionApplied = true;
			const initialSegmentIndex = audioSegmentIndexAtOffset(startOffsetMs);
			const changesAudioSegment =
				hasAudioPlaylist && initialSegmentIndex !== activeAudioSegmentIndex;
			setPlaybackPosition(startOffsetMs);
			if (changesAudioSegment) return;
		}
		if (hasAudioPlaylist && pendingSegmentLocalOffsetMs != null) {
			videoElement.currentTime = pendingSegmentLocalOffsetMs / 1000;
			pendingSegmentLocalOffsetMs = null;
		}
		suppressSegmentPauseEvent = false;
		if (pendingPlayAfterSegmentLoad) {
			pendingPlayAfterSegmentLoad = false;
			void videoElement.play().catch(() => {
				suppressSegmentPlayEvent = false;
				paused = true;
				showControls = true;
				syncMediaSessionState();
				onpause?.();
			});
		}
	}

	function handleCanPlay() {
		if (videoElement) {
			durationMs =
				durationMsOverride && durationMsOverride > 0
					? durationMsOverride
					: videoElement.duration * 1000;
			currentTimeMs = globalMediaOffsetMs();
			playbackCompleted =
				hasAudioPlaylist && activeAudioSegmentIndex < audioSegments.length - 1
					? false
					: videoElement.ended;
		}
		syncMediaSessionState();
		oncanplay?.();
	}

	function handleEnded() {
		const shouldForwardDeferredPause = deferredSegmentEndPause;
		deferredSegmentEndPause = false;
		if (deferredSegmentPauseTimeout) {
			clearTimeout(deferredSegmentPauseTimeout);
			deferredSegmentPauseTimeout = null;
		}
		if (hasAudioPlaylist && activeAudioSegment) {
			currentTimeMs = activeAudioSegment.endOffsetMs;
			paused = true;
			playbackCompleted = false;
			syncActiveCaptionLines();
			const shouldStopAtBoundary = onsegmentended?.(currentTimeMs) === true;
			const hasNextSegment = activeAudioSegmentIndex + 1 < audioSegments.length;
			ontimeupdate?.();
			if (shouldStopAtBoundary) {
				showControls = true;
				syncMediaSessionState();
				if (
					shouldForwardDeferredPause &&
					shouldForwardDeferredAudioPlaylistPause(shouldStopAtBoundary, hasNextSegment)
				) {
					onpause?.();
				}
				return;
			}

			const nextSegmentIndex = activeAudioSegmentIndex + 1;
			if (hasNextSegment) {
				switchAudioSegment(nextSegmentIndex, 0, { resumePlayback: true });
				return;
			}
		}
		if (videoElement) {
			currentTimeMs = globalMediaOffsetMs();
			paused = videoElement.paused;
		}
		playbackCompleted = true;
		showControls = true;
		syncMediaSessionState();
		if (shouldForwardDeferredPause && shouldForwardDeferredAudioPlaylistPause(false, false)) {
			onpause?.();
		}
		onended?.();
	}

	function handlePauseEvent() {
		if (suppressSegmentPauseEvent) {
			suppressSegmentPauseEvent = false;
			return;
		}
		if (
			hasAudioPlaylist &&
			activeAudioSegment &&
			videoElement &&
			isAudioPlaylistSegmentEndPause(
				videoElement.currentTime * 1000,
				activeAudioSegment.durationMs,
				videoElement.ended
			)
		) {
			deferredSegmentEndPause = true;
			currentTimeMs = activeAudioSegment.endOffsetMs;
			paused = true;
			deferredSegmentPauseTimeout = setTimeout(() => {
				deferredSegmentPauseTimeout = null;
				if (!deferredSegmentEndPause) return;
				deferredSegmentEndPause = false;
				showControls = true;
				syncMediaSessionState();
				onpause?.();
			}, SEGMENT_END_PAUSE_DEFER_MS);
			return;
		}
		if (videoElement) {
			currentTimeMs = globalMediaOffsetMs();
			paused = videoElement.paused;
		}
		if (!questionPendingControls || questionPresentationKey !== lastQuestionPresentationKey) {
			showControls = true;
			scheduleHide();
		}
		syncMediaSessionState();
		onpause?.();
	}

	function handlePlayEvent() {
		const isSegmentResumeEvent = suppressSegmentPlayEvent;
		suppressSegmentPlayEvent = false;
		if (videoElement) {
			paused = videoElement.paused;
			playbackCompleted = videoElement.ended;
		}
		startedPlaybackOnce = true;
		if (!isSegmentResumeEvent) {
			showControls = true;
			scheduleHide();
		}
		syncMediaSessionState();
		if (isSegmentResumeEvent) return;
		onplay?.();
	}

	function handleError(e: Event) {
		pendingSegmentLocalOffsetMs = null;
		pendingPlayAfterSegmentLoad = false;
		suppressSegmentPauseEvent = false;
		suppressSegmentPlayEvent = false;
		deferredSegmentEndPause = false;
		if (deferredSegmentPauseTimeout) {
			clearTimeout(deferredSegmentPauseTimeout);
			deferredSegmentPauseTimeout = null;
		}
		onerror?.(e);
	}

	function handleRateChange() {
		if (!videoElement) return;
		if (isSupportedPlaybackRate(videoElement.playbackRate)) {
			if (videoElement.playbackRate !== playbackRate) {
				playbackRateDirection = videoElement.playbackRate > playbackRate ? 1 : -1;
				playbackRate = videoElement.playbackRate;
				void sliderPlaybackRate.set(playbackRate, { duration: 0 });
			}
		}
		syncMediaSessionPositionState();
	}

	function handlePreviewVideoLoadedMetadata() {
		previewVideoReady = true;
		syncPreviewVideo();
	}

	function togglePlayPause() {
		if (disabled || questionControlsLocked || !videoElement) return;
		if (endedPlayback) {
			setMainVideoCurrentTime(0);
			void play().catch(() => {});
			return;
		}
		if (videoElement.paused) {
			void play().catch(() => {});
			return;
		}
		videoElement.pause();
	}

	function toggleMute() {
		if (!videoElement) return;
		if (muted || volume === 0) {
			muted = false;
			volume = volumeBeforeMute > 0 ? volumeBeforeMute : 1;
		} else {
			volumeBeforeMute = volume;
			muted = true;
		}
		videoElement.muted = muted;
		videoElement.volume = volume;
	}

	function setVolume(newVolume: number) {
		if (!videoElement) return;
		volume = clamp(newVolume, 0, 1);
		muted = volume === 0;
		videoElement.volume = volume;
		videoElement.muted = muted;
	}

	function handleVolumePointerDown(event: PointerEvent) {
		if (event.button !== 0) return;
		const slider = event.currentTarget;
		if (!(slider instanceof HTMLDivElement)) return;
		event.stopPropagation();
		event.preventDefault();
		slider.setPointerCapture(event.pointerId);
		draggingVolume = true;
		updateVolumeFromPointer(event, slider);
	}

	function handleVolumePointerMove(event: PointerEvent) {
		if (!draggingVolume) return;
		const slider = event.currentTarget;
		if (!(slider instanceof HTMLDivElement)) return;
		updateVolumeFromPointer(event, slider);
	}

	function handleVolumePointerUp(event: PointerEvent) {
		if (!draggingVolume) return;
		const slider = event.currentTarget;
		if (slider instanceof HTMLDivElement && slider.hasPointerCapture(event.pointerId)) {
			slider.releasePointerCapture(event.pointerId);
		}
		draggingVolume = false;
	}

	function updateVolumeFromPointer(event: PointerEvent, slider: HTMLDivElement) {
		const rect = slider.getBoundingClientRect();
		const ratio = clamp(
			(event.clientX - rect.left - VOLUME_SLIDER_PADDING_PX) /
				(rect.width - VOLUME_SLIDER_PADDING_PX * 2),
			0,
			1
		);
		setVolume(ratio);
	}

	function scheduleVolumeHide() {
		if (volumeHideTimeout) clearTimeout(volumeHideTimeout);
		volumeHideTimeout = setTimeout(() => {
			if (!draggingVolume) showVolumeSlider = false;
		}, 800);
	}

	$effect(() => {
		effectiveVolume = muted ? 0 : volume;
	});

	function handleContainerClick() {
		if (manualPlaybackPrompt) {
			startPlaybackFromUserGesture();
			return;
		}
		if (touchPress && startedPlaybackOnce && !endedPlayback) {
			showControls = !touchPress.controlsWereVisible;
			return;
		}
		togglePlayPause();
	}

	function handlePointerDown(event: PointerEvent) {
		touchPress =
			event.pointerType === 'touch' && isOpenAccessPage()
				? { controlsWereVisible: visibleControls }
				: null;
	}

	function startPlaybackFromUserGesture() {
		if (onmanualplayrequest) {
			onmanualplayrequest();
			return;
		}
		if (disabled || !videoElement) return;
		void play().catch(() => {});
	}

	function getSeekDetails(clientX: number, track: HTMLDivElement) {
		if (disabled || questionControlsLocked || !videoElement || durationMs <= 0) return;

		const rect = track.getBoundingClientRect();
		const pointerOffsetPx = clamp(clientX - rect.left, 0, rect.width);
		const clickRatio = clamp(pointerOffsetPx / rect.width, 0, 1);
		const fromOffsetMs = dragStartOffsetMs ?? Math.round(currentTimeMs);
		const requestedOffsetMs = Math.round(durationMs * clickRatio);
		const unboundedAllowedSeekOffsetMs =
			allowFullSeek && durationMs > 0 ? durationMs : Math.max(fromOffsetMs, furthestOffsetMs ?? 0);
		const allowedSeekOffsetMs =
			maxSeekOffsetMs == null
				? unboundedAllowedSeekOffsetMs
				: Math.min(unboundedAllowedSeekOffsetMs, maxSeekOffsetMs);
		const locked = requestedOffsetMs > allowedSeekOffsetMs;

		return {
			requestedOffsetMs,
			pointerOffsetPx,
			locked
		};
	}

	function syncPreviewVideo() {
		if (!previewVideoElement || !previewVideoReady) return;

		const nextPreviewTime = previewDisplayOffsetMs / 1000;
		if (
			Math.abs(previewVideoElement.currentTime - nextPreviewTime) < PREVIEW_VIDEO_SEEK_TOLERANCE_S
		) {
			markPreviewFrameReadyIfSynced();
			return;
		}

		previewVideoFrameReady = false;
		previewVideoElement.currentTime = nextPreviewTime;
	}

	function activatePreviewVideo() {
		if (!src) return;
		clearPreviewVideoDeactivateTimeout();
		if (previewVideoActivated) return;
		previewVideoActivated = true;
	}

	function clearPreviewVideoDeactivateTimeout() {
		if (!previewVideoDeactivateTimeout) return;
		clearTimeout(previewVideoDeactivateTimeout);
		previewVideoDeactivateTimeout = null;
	}

	function deactivatePreviewVideo() {
		clearPreviewVideoDeactivateTimeout();
		previewVideoActivated = false;
		previewVideoReady = false;
		previewVideoFrameReady = false;
		lastCapturedPreviewFrameTimeS = null;
		snapshotCanvasHasFrame = false;
	}

	function schedulePreviewVideoDeactivate(delayMs: number = PREVIEW_VIDEO_IDLE_DEACTIVATE_MS) {
		if (!previewVideoActivated) return;
		clearPreviewVideoDeactivateTimeout();
		previewVideoDeactivateTimeout = setTimeout(() => {
			if (seekPreviewVisible || draggingSeek) return;

			deactivatePreviewVideo();
		}, delayMs);
	}

	function markPreviewFrameReadyIfSynced() {
		if (!previewVideoElement || !previewVideoReady) return;
		if (previewVideoElement.readyState < HTMLMediaElement.HAVE_CURRENT_DATA) return;

		const nextPreviewTime = previewDisplayOffsetMs / 1000;
		if (
			Math.abs(previewVideoElement.currentTime - nextPreviewTime) >= PREVIEW_VIDEO_SEEK_TOLERANCE_S
		) {
			return;
		}

		previewVideoFrameReady = true;
		if (
			lastCapturedPreviewFrameTimeS != null &&
			Math.abs(lastCapturedPreviewFrameTimeS - previewVideoElement.currentTime) <
				PREVIEW_FRAME_REDRAW_EPSILON_S
		) {
			return;
		}

		captureSnapshotFromVideo(previewVideoElement);
		lastCapturedPreviewFrameTimeS = previewVideoElement.currentTime;
	}

	function clearSnapshotCanvas() {
		if (!snapshotCanvasElement) return;
		const ctx = snapshotCanvasElement.getContext('2d');
		if (!ctx) return;
		ctx.clearRect(0, 0, snapshotCanvasElement.width, snapshotCanvasElement.height);
		snapshotCanvasHasFrame = false;
	}

	function captureSnapshotFromVideo(sourceVideo: HTMLVideoElement | null) {
		if (!snapshotCanvasElement || !sourceVideo) return;
		if (sourceVideo.readyState < HTMLMediaElement.HAVE_CURRENT_DATA) return;
		const ctx = snapshotCanvasElement.getContext('2d');
		if (!ctx) return;
		const sourceWidth = sourceVideo.videoWidth;
		const sourceHeight = sourceVideo.videoHeight;
		if (sourceWidth === 0 || sourceHeight === 0) return;

		if (
			snapshotCanvasElement.width !== sourceWidth ||
			snapshotCanvasElement.height !== sourceHeight
		) {
			snapshotCanvasElement.width = sourceWidth;
			snapshotCanvasElement.height = sourceHeight;
		} else {
			ctx.clearRect(0, 0, sourceWidth, sourceHeight);
		}

		ctx.drawImage(sourceVideo, 0, 0, sourceWidth, sourceHeight);
		snapshotCanvasHasFrame = true;
	}

	function captureMainVideoSnapshot() {
		captureSnapshotFromVideo(videoElement instanceof HTMLVideoElement ? videoElement : null);
	}

	function showSeekPreview(pointerOffsetPx: number, offsetMs: number) {
		activatePreviewVideo();
		if (!seekPreviewVisible && !snapshotCanvasHasFrame) {
			captureMainVideoSnapshot();
		}
		seekPreviewVisible = true;
		seekPreviewX = pointerOffsetPx;
		seekPreviewOffsetMs = offsetMs;
		syncPreviewVideo();
	}

	function hideSeekPreview() {
		seekPreviewVisible = false;
		schedulePreviewVideoDeactivate();
	}

	function updateSeekPreviewFromClientX(clientX: number, track: HTMLDivElement) {
		const details = getSeekDetails(clientX, track);
		if (!details) {
			hoveringLockedSeek = false;
			hideSeekPreview();
			return;
		}

		hoveringLockedSeek = details.locked;
		if (details.locked) {
			hideSeekPreview();
			return;
		}

		showSeekPreview(details.pointerOffsetPx, details.requestedOffsetMs);
		if (draggingSeek) {
			previewSeek(details.requestedOffsetMs);
		}
	}

	function handleSeekHover(event: MouseEvent) {
		if (touchPress) return;
		const track = event.currentTarget;
		if (!(track instanceof HTMLDivElement)) {
			hoveringLockedSeek = false;
			return;
		}

		updateSeekPreviewFromClientX(event.clientX, track);
	}

	function handleSeekMouseEnter(event: MouseEvent) {
		handleSeekHover(event);
	}

	function previewSeek(offsetMs: number) {
		if (disabled || questionControlsLocked) return;
		dragPreviewOffsetMs = offsetMs;
	}

	function cancelSeekInteraction(
		track: HTMLDivElement | null,
		pointerId: number | null,
		{ syncToPlayback = false }: { syncToPlayback?: boolean } = {}
	) {
		if (track && pointerId != null && track.hasPointerCapture(pointerId)) {
			track.releasePointerCapture(pointerId);
		}

		draggingSeek = false;
		dragStartOffsetMs = null;
		dragPreviewOffsetMs = null;
		hoveringLockedSeek = false;
		hideSeekPreview();

		if (syncToPlayback && videoElement) {
			currentTimeMs = Math.round(globalMediaOffsetMs());
		}
	}

	function commitSeek(offsetMs: number, fromOffsetMs: number) {
		if (disabled || questionControlsLocked || !videoElement) return;
		setMainVideoCurrentTime(offsetMs);
		if (durationMs > 0 && offsetMs >= durationMs) return;
		onseek?.(offsetMs, fromOffsetMs);
	}

	function handleSeekPointerDown(event: PointerEvent) {
		if (event.button !== 0 || disabled || questionControlsLocked) return;

		const track = event.currentTarget;
		if (!(track instanceof HTMLDivElement) || !videoElement) return;

		event.stopPropagation();
		event.preventDefault();
		const details = getSeekDetails(event.clientX, track);
		if (!details) return;
		if (details.locked) {
			hoveringLockedSeek = true;
			hideSeekPreview();
			return;
		}

		track.setPointerCapture(event.pointerId);
		draggingSeek = true;
		dragStartOffsetMs = Math.round(currentTimeMs);
		hoveringLockedSeek = details.locked;
		showSeekPreview(details.pointerOffsetPx, details.requestedOffsetMs);
		previewSeek(details.requestedOffsetMs);
	}

	function handleSeekPointerMove(event: PointerEvent) {
		const track = event.currentTarget;
		if (!(track instanceof HTMLDivElement)) return;
		if (disabled || questionControlsLocked) {
			if (draggingSeek) {
				cancelSeekInteraction(track, event.pointerId, { syncToPlayback: true });
			}
			return;
		}

		if (!draggingSeek) {
			if (event.buttons !== 0) return;
			updateSeekPreviewFromClientX(event.clientX, track);
			return;
		}

		const details = getSeekDetails(event.clientX, track);
		if (!details) return;

		hoveringLockedSeek = details.locked;
		if (details.locked) {
			cancelSeekInteraction(track, event.pointerId, { syncToPlayback: true });
			return;
		}

		updateSeekPreviewFromClientX(event.clientX, track);
	}

	function finishSeekDrag(event: PointerEvent) {
		const track = event.currentTarget;
		if (!(track instanceof HTMLDivElement)) return;
		if (disabled || questionControlsLocked) {
			cancelSeekInteraction(track, event.pointerId, { syncToPlayback: true });
			return;
		}
		if (!draggingSeek) return;

		const details = getSeekDetails(event.clientX, track);
		const fromOffsetMs = dragStartOffsetMs ?? Math.round(currentTimeMs);
		if (details == null || details.locked) {
			cancelSeekInteraction(track, event.pointerId, { syncToPlayback: true });
			return;
		}

		cancelSeekInteraction(track, event.pointerId);

		if (details.requestedOffsetMs !== fromOffsetMs) {
			commitSeek(details.requestedOffsetMs, fromOffsetMs);
		}
	}

	function cancelSeekDrag(event: PointerEvent) {
		const track = event.currentTarget;
		if (!(track instanceof HTMLDivElement)) return;
		if (disabled || questionControlsLocked) {
			cancelSeekInteraction(track, event.pointerId, { syncToPlayback: true });
			return;
		}
		if (!draggingSeek) return;
		cancelSeekInteraction(track, event.pointerId, { syncToPlayback: true });
	}

	function scheduleHide(delayMs: number = 3000) {
		if (hideTimeout) {
			clearTimeout(hideTimeout);
		}
		hideTimeout = setTimeout(() => {
			if (
				pointerInsidePlayer ||
				draggingSeek ||
				draggingVolume ||
				seekPreviewVisible ||
				showVolumeSlider ||
				showPlaybackSpeedMenu
			) {
				scheduleHide(delayMs);
				return;
			}
			showControls = false;
		}, delayMs);
	}

	function clearQuestionPresentationHideTimeout() {
		if (!questionPresentationHideTimeout) return;
		clearTimeout(questionPresentationHideTimeout);
		questionPresentationHideTimeout = null;
	}

	function scheduleQuestionPresentationHide() {
		if (hideTimeout) {
			clearTimeout(hideTimeout);
			hideTimeout = null;
		}
		clearQuestionPresentationHideTimeout();
		questionPresentationHideTimeout = setTimeout(() => {
			questionPresentationHideTimeout = null;
			if (!questionPendingControls) return;
			if (disabled || pointerInsidePlayer || draggingSeek || draggingVolume || seekPreviewVisible) {
				scheduleQuestionPresentationHide();
				return;
			}
			showControls = false;
		}, QUESTION_PRESENTATION_CONTROLS_HIDE_MS);
	}

	function handleMouseMove() {
		if (disabled) return;
		showControls = true;
		scheduleHide();
	}

	function handleMouseEnter() {
		if (disabled) return;
		pointerInsidePlayer = !touchPress;
		showControls = true;
		scheduleHide();
	}

	function handleMouseLeave() {
		pointerInsidePlayer = false;
		showPlaybackSpeedMenu = false;
		if (hideTimeout) {
			clearTimeout(hideTimeout);
			hideTimeout = null;
		}
		clearQuestionPresentationHideTimeout();
		hoveringLockedSeek = false;
		hideSeekPreview();
		if (questionPendingControls) {
			if (!disabled && showControls) {
				scheduleQuestionPresentationHide();
			}
			return;
		}
		showControls = false;
	}

	function showKeyboardIndicator(action: KeyboardActionIndicator) {
		if (keyboardActionIndicatorTimeout) {
			clearTimeout(keyboardActionIndicatorTimeout);
		}
		if (keyboardActionOverlayUnmountTimeout) {
			clearTimeout(keyboardActionOverlayUnmountTimeout);
			keyboardActionOverlayUnmountTimeout = null;
		}
		if (keyboardActionOverlayFreshTimeout) {
			clearTimeout(keyboardActionOverlayFreshTimeout);
			keyboardActionOverlayFreshTimeout = null;
		}

		const shouldAnimateIn = !keyboardActionOverlayMounted;
		keyboardActionIndicator = action;
		keyboardActionOverlayMounted = true;
		keyboardActionOverlayVisible = true;
		keyboardActionOverlayFresh = shouldAnimateIn;

		if (shouldAnimateIn) {
			keyboardActionOverlayFreshTimeout = setTimeout(() => {
				keyboardActionOverlayFresh = false;
				keyboardActionOverlayFreshTimeout = null;
			}, 180);
		}

		keyboardActionIndicatorTimeout = setTimeout(() => {
			keyboardActionIndicatorTimeout = null;
			keyboardActionOverlayVisible = false;
			keyboardActionOverlayFresh = false;
			keyboardActionOverlayUnmountTimeout = setTimeout(() => {
				if (!keyboardActionOverlayVisible) {
					keyboardActionOverlayMounted = false;
					keyboardActionIndicator = null;
				}
				keyboardActionOverlayUnmountTimeout = null;
			}, 220);
		}, 450);
	}

	function handleKeyboardPlayPause() {
		if (manualPlaybackPrompt) {
			showKeyboardIndicator('play');
			startPlaybackFromUserGesture();
			return;
		}
		if (disabled || !videoElement) return;
		showKeyboardIndicator(endedPlayback || videoElement.paused ? 'play' : 'pause');
		togglePlayPause();
	}

	function handleKeyboardMuteToggle() {
		if (!videoElement) return;
		showKeyboardIndicator(muted || volume === 0 ? 'unmute' : 'mute');
		toggleMute();
	}

	function skipBy(direction: 'skipForward' | 'skipBackward') {
		if (disabled || questionControlsLocked || !videoElement || durationMs <= 0) return;

		const fromOffsetMs = Math.round(currentTimeMs);
		const directionMultiplier = direction === 'skipBackward' ? -1 : 1;
		const requestedOffsetMs = fromOffsetMs + directionMultiplier * SKIP_INTERVAL_MS;
		const targetOffsetMs = Math.round(clamp(requestedOffsetMs, 0, seekLimitOffsetMs));

		if (targetOffsetMs === fromOffsetMs) return;
		commitSeek(targetOffsetMs, fromOffsetMs);
	}

	function handleKeyboardSkip(direction: 'skipForward' | 'skipBackward') {
		if (disabled || questionControlsLocked || !videoElement || durationMs <= 0) return;

		showKeyboardIndicator(direction);
		skipBy(direction);
	}

	function isKeyboardEventWithinPlayer(event: KeyboardEvent): boolean {
		if (!playerContainerElement) return false;

		const eventTarget = event.target;
		const targetInsidePlayer =
			eventTarget instanceof Node && playerContainerElement.contains(eventTarget);
		const activeElementInsidePlayer =
			typeof document !== 'undefined' &&
			document.activeElement instanceof Node &&
			playerContainerElement.contains(document.activeElement);

		return targetInsidePlayer || activeElementInsidePlayer;
	}

	function handleKeydown(event: KeyboardEvent) {
		if (!isKeyboardEventWithinPlayer(event)) return;

		if (event.key === ' ' || event.key === 'k' || event.key === 'K') {
			event.preventDefault();
			handleKeyboardPlayPause();
		} else if (event.key === 'm' || event.key === 'M') {
			event.preventDefault();
			handleKeyboardMuteToggle();
		} else if (event.key === 'ArrowRight') {
			event.preventDefault();
			handleKeyboardSkip('skipForward');
		} else if (event.key === 'ArrowLeft') {
			event.preventDefault();
			handleKeyboardSkip('skipBackward');
		}
	}

	function handleAudioSurfaceKeydown(event: KeyboardEvent) {
		if (disabled) return;
		if (event.key !== 'Enter' && event.key !== ' ') return;

		event.preventDefault();
		event.stopPropagation();
		handleContainerClick();
	}
</script>

<!-- svelte-ignore a11y_click_events_have_key_events -->
<!-- svelte-ignore a11y_no_static_element_interactions -->
<div
	bind:this={playerContainerElement}
	class="relative overflow-hidden rounded-3xl border border-slate-800/80 bg-black oa-mobile:rounded-none oa-mobile:border-0 oa-mobile:bg-white"
	class:aspect-video={measuredMediaAspectRatio == null}
	style:aspect-ratio={measuredMediaAspectRatio ? String(measuredMediaAspectRatio) : undefined}
	onkeydown={handleKeydown}
	onpointerdowncapture={handlePointerDown}
	onmousemove={handleMouseMove}
	onmouseenter={handleMouseEnter}
	onmouseleave={handleMouseLeave}
>
	{#if keyboardActionOverlayMounted && keyboardActionIndicator != null}
		<div
			class="pointer-events-none absolute inset-0 z-20 flex items-center justify-center transition-opacity duration-200 {keyboardActionOverlayVisible
				? 'opacity-100'
				: 'opacity-0'}"
		>
			<div
				class="flex h-24 w-24 items-center justify-center rounded-full bg-black/45 backdrop-blur-sm transition-transform duration-200 {keyboardActionOverlayVisible
					? 'scale-100'
					: 'scale-95'} {keyboardActionOverlayFresh ? 'scale-75' : ''}"
			>
				{#if keyboardActionIndicator === 'play'}
					<PlaySolid class="size-16 translate-x-0.5 text-white" />
				{:else if keyboardActionIndicator === 'pause'}
					<PauseSolid class="size-14 text-white" />
				{:else if keyboardActionIndicator === 'mute'}
					<VolumeMuteSolid class="size-12 text-white" />
				{:else if keyboardActionIndicator === 'skipForward'}
					<SkipForwardIcon class="size-12" />
				{:else if keyboardActionIndicator === 'skipBackward'}
					<SkipBackwardIcon class="size-12" />
				{:else}
					<VolumeUpSolid class="size-12 text-white" />
				{/if}
			</div>
		</div>
	{/if}

	{#if mediaKind === 'audio'}
		<div
			class="h-full w-full {disabled ? 'pointer-events-none' : ''}"
			role="button"
			tabindex={0}
			aria-label={paused ? 'Play' : 'Pause'}
			onclick={handleContainerClick}
			onkeydown={handleAudioSurfaceKeydown}
		>
			{#if visual}
				{@render visual(
					currentTimeMs,
					paused,
					videoElement,
					visualQuestionBoundaryMs,
					timelineMediaBaseOffsetMs
				)}
			{/if}
		</div>
		<audio
			bind:this={videoElement}
			src={mainMediaSrc}
			preload="auto"
			ontimeupdate={handleTimeUpdate}
			oncanplay={handleCanPlay}
			onended={handleEnded}
			onplay={handlePlayEvent}
			onpause={handlePauseEvent}
			onratechange={handleRateChange}
			onerror={handleError}
			onloadedmetadata={handleLoadedMetadata}
		>
			{#if captionsSrc}
				<track
					bind:this={captionsTrackElement}
					kind="captions"
					label="Captions"
					src={captionsSrc}
					onload={syncCaptionTrackMode}
				/>
			{/if}
		</audio>
		{#if hasAudioPlaylist && audioSegments[activeAudioSegmentIndex + 1]}
			<audio src={audioSegments[activeAudioSegmentIndex + 1].src} preload="auto" aria-hidden="true"
			></audio>
		{/if}
	{:else}
		<!-- svelte-ignore a11y_media_has_caption -->
		<video
			bind:this={videoElement}
			{src}
			playsinline
			preload="auto"
			tabindex={0}
			class="h-full w-full object-contain {disabled ? 'pointer-events-none' : ''}"
			onclick={handleContainerClick}
			ontimeupdate={handleTimeUpdate}
			oncanplay={handleCanPlay}
			onended={handleEnded}
			onplay={handlePlayEvent}
			onpause={handlePauseEvent}
			onratechange={handleRateChange}
			onerror={handleError}
			onloadedmetadata={handleLoadedMetadata}
		>
			{#if captionsSrc}
				<track
					bind:this={captionsTrackElement}
					kind="captions"
					label="Captions"
					src={captionsSrc}
					onload={syncCaptionTrackMode}
				/>
			{/if}
		</video>
	{/if}

	{#if manualPlaybackPrompt}
		<div class="absolute inset-0 z-10 flex items-center justify-center px-6">
			<button
				class="flex h-24 w-24 items-center justify-center rounded-full border border-white/20 bg-black/60 text-white shadow-2xl backdrop-blur-md transition duration-150 hover:scale-105 hover:bg-black/70 oa-mobile:size-16"
				onclick={(event: MouseEvent) => {
					event.stopPropagation();
					startPlaybackFromUserGesture();
				}}
				aria-label="Play lecture video"
			>
				<PlaySolid class="size-11 translate-x-0.5 text-white oa-mobile:size-8" />
			</button>
		</div>
	{/if}

	{#if !disabled && visibleControls && (subtitleText == null || landscape)}
		<div
			class="pointer-events-none absolute inset-x-0 top-4 z-[11] hidden justify-center px-4 sm:flex oa-mobile:top-1 oa-mobile:justify-start oa-mobile:pr-48 oa-mobile:pl-0"
		>
			<div
				class="pointer-events-auto rounded-full bg-black/30 p-1 oa-mobile:min-w-0 oa-mobile:bg-transparent"
			>
				<div
					class="flex h-8 items-center rounded-full px-3 text-sm font-medium text-white"
					style={OVERLAY_TEXT_SHADOW}
				>
					<span class="max-w-[32rem] truncate">{titleText}</span>
				</div>
			</div>
		</div>
	{/if}

	{#if actions && (visibleControls || manualPlaybackPrompt || actionsPinned)}
		<div class="absolute bottom-2 left-3 z-20 flex gap-2">
			{@render actions()}
		</div>
	{/if}

	{#if (!disabled || questionPendingControls) && !manualPlaybackPrompt}
		<div
			class="pointer-events-none absolute inset-x-0 bottom-0 transition-opacity duration-200 ease-out select-none oa-mobile:top-0 oa-mobile:flex oa-mobile:flex-col oa-mobile:justify-end oa-mobile:bg-black/45 oa-mobile:transition-[opacity,visibility] {questionPendingControls &&
			disabled
				? 'oa-mobile:hidden'
				: ''} {visibleControls ? '' : 'oa-mobile:invisible'}"
			style="opacity: {visibleControls ? 1 : 0};"
		>
			<div class="px-4 pt-10 oa-mobile:px-3 oa-mobile:pt-0 {actions ? 'oa-mobile:pb-12' : ''}">
				<div
					class="pointer-events-none relative mb-1 transition-all duration-200 ease-out oa-mobile:hidden"
					style="opacity: {knowledgeChecksVisible
						? 1
						: 0}; transform: translateY({knowledgeChecksVisible ? 0 : 6}px);"
				>
					{#snippet diamond(state: QuestionMarkerState)}
						<div
							class="relative flex size-3.5 shrink-0 items-center justify-center [filter:drop-shadow(0_1px_1px_rgba(0,0,0,0.3))]"
						>
							{#if state === 'correct'}
								<div
									class="absolute inset-0 rotate-45 rounded-sm border border-emerald-700 bg-emerald-500"
								></div>
								<CheckOutline class="relative z-10 size-2 text-white" />
							{:else if state === 'incorrect'}
								<div
									class="absolute inset-0 rotate-45 rounded-sm border border-rose-700 bg-rose-500"
								></div>
								<CloseOutline class="relative z-10 size-2 text-white" />
							{:else if state === 'answered'}
								<div
									class="absolute inset-0 rotate-45 rounded-sm border border-slate-500 bg-slate-300"
								></div>
								<CheckOutline class="relative z-10 size-2 text-slate-700" />
							{:else if state === 'skipped'}
								<div
									class="absolute inset-0 rotate-45 rounded-sm border border-slate-500 bg-slate-400"
								></div>
								<ArrowRightOutline class="relative z-10 size-2 text-white" />
							{:else}
								<div
									class="absolute inset-0 rotate-45 rounded-sm border border-amber-600 bg-amber-400"
								></div>
								<span class="relative z-10 text-[8px] leading-none font-bold text-white">?</span>
							{/if}
						</div>
					{/snippet}
					{#if durationMs > 0}
						{#each markerClusters as cluster (cluster.key)}
							{@const isActive = activeClusterKey === cluster.key}
							{@const isMulti = cluster.markers.length > 1}
							{@const clusterInteractive =
								knowledgeChecksVisible &&
								cluster.markers.some((marker) => marker.state !== 'upcoming')}
							{@const fadeDuration = cluster.markers.some((m) => shouldFadeMarker(m.id, m.state))
								? 300
								: 0}
							<div
								class="absolute bottom-0 -translate-x-1/2 {clusterInteractive
									? 'pointer-events-auto'
									: 'pointer-events-none'}"
								style="left: {cluster.centerPct}%;"
								in:fade={{ duration: fadeDuration }}
								onmouseenter={() => {
									if (clusterInteractive) activateCluster(cluster.key);
								}}
								onmouseleave={() => {
									if (activeClusterKey === cluster.key) scheduleClusterCollapse(cluster.key);
								}}
								onfocusin={() => {
									if (clusterInteractive) activateCluster(cluster.key);
								}}
								onfocusout={(event) => handleClusterFocusOut(event, cluster.key)}
							>
								<div class="rounded-xl bg-black/30 p-1">
									{#if isMulti}
										{#key `${cluster.key}-${isActive ? 'expanded' : 'compact'}`}
											{#if !isActive}
												<button
													type="button"
													class="flex items-center rounded-lg px-1.5 py-1 transition-colors duration-150 ease-out disabled:cursor-default {clusterInteractive
														? 'cursor-pointer hover:bg-white/10 focus-visible:bg-white/10'
														: ''}"
													aria-label={`Show ${cluster.markers.length} learning checks`}
													aria-expanded={clusterInteractive ? isActive : undefined}
													disabled={!clusterInteractive}
													onclick={(e) => {
														e.stopPropagation();
														if (clusterInteractive) toggleClusterExpansion(cluster.key);
													}}
												>
													{#each cluster.markers as marker, idx (marker.id)}
														<div class="relative {idx > 0 ? '-ml-1.5' : ''}">
															{@render diamond(marker.state)}
														</div>
													{/each}
													<span
														class="ml-1.5 text-[10px] leading-none font-semibold text-white tabular-nums"
														style={OVERLAY_TEXT_SHADOW}
													>
														×{cluster.markers.length}
													</span>
												</button>
											{:else}
												<div
													class="flex flex-col gap-0.5 rounded-lg pb-0.5"
													transition:fade={{ duration: 100 }}
												>
													{#each cluster.markers as marker (marker.id)}
														{@const itemInteractive =
															knowledgeChecksVisible && marker.state !== 'upcoming'}
														<button
															type="button"
															class="flex items-center gap-1.5 rounded px-1.5 py-1 text-left transition-colors duration-150 ease-out disabled:cursor-default {itemInteractive
																? 'cursor-pointer hover:bg-white/10 focus-visible:bg-white/10'
																: ''}"
															aria-label={markerAriaLabel(marker)}
															disabled={!itemInteractive}
															onclick={(e) => {
																e.stopPropagation();
																activeClusterKey = null;
																onquestionclick?.(marker.id);
															}}
														>
															{@render diamond(marker.state)}
															<span
																class="text-[10px] leading-tight font-medium whitespace-nowrap text-white"
																style={OVERLAY_TEXT_SHADOW}
															>
																{markerDisplayLabel(marker)}
															</span>
														</button>
													{/each}
												</div>
											{/if}
										{/key}
									{:else}
										{@const marker = cluster.markers[0]}
										{@const markerInteractive =
											knowledgeChecksVisible && marker.state !== 'upcoming'}
										<div class="relative">
											<div
												class="pointer-events-none absolute bottom-full left-1/2 mb-2 transition-all duration-150 ease-out"
												style="transform: translateX(-50%) translateY({isActive
													? '0px'
													: '4px'}); opacity: {isActive ? 1 : 0};"
											>
												<div
													class="rounded-md bg-slate-900/95 px-2 py-1 text-[10px] font-medium tracking-wide whitespace-nowrap text-white shadow-lg ring-1 ring-white/10"
												>
													{markerDisplayLabel(marker)}
												</div>
											</div>
											<button
												type="button"
												class="flex items-center justify-center rounded-lg px-1.5 py-1 transition-colors duration-200 ease-out disabled:cursor-default {markerInteractive
													? 'cursor-pointer hover:bg-white/10 focus-visible:bg-white/10'
													: ''}"
												aria-label={markerAriaLabel(marker)}
												disabled={!markerInteractive}
												onclick={(e) => {
													e.stopPropagation();
													activeClusterKey = null;
													onquestionclick?.(marker.id);
												}}
											>
												{@render diamond(marker.state)}
											</button>
										</div>
									{/if}
								</div>
							</div>
						{/each}
					{/if}
				</div>
				<!-- svelte-ignore a11y_click_events_have_key_events -->
				<!-- svelte-ignore a11y_no_static_element_interactions -->
				<div
					class="pointer-events-auto cursor-default pb-4 oa-mobile:flex oa-mobile:flex-col-reverse oa-mobile:pb-0"
					onclick={(e) => e.stopPropagation()}
				>
					<div
						bind:clientWidth={trackWidth}
						class="pointer-events-auto relative touch-none py-2 {hoveringLockedSeek
							? 'cursor-not-allowed'
							: 'cursor-pointer'}"
						onclick={(event: MouseEvent) => {
							event.stopPropagation();
						}}
						onpointerdown={handleSeekPointerDown}
						onpointermove={handleSeekPointerMove}
						onpointerup={finishSeekDrag}
						onpointercancel={cancelSeekDrag}
						onmouseenter={handleSeekMouseEnter}
						onmousemove={handleSeekHover}
						onmouseleave={() => {
							hoveringLockedSeek = false;
							hideSeekPreview();
						}}
					>
						<div
							class="pointer-events-none absolute bottom-full z-10 mb-2 flex w-56 max-w-72 flex-col items-center gap-1.5 transition-opacity duration-200 ease-out"
							style="left: {clampedPreviewX}px; transform: translateX(-50%); opacity: {seekPreviewVisible
								? 1
								: 0};"
						>
							<div
								class="w-full overflow-hidden rounded-lg border border-slate-200/90 bg-slate-950 bg-clip-border shadow-xl"
							>
								<div class="relative aspect-video overflow-hidden bg-slate-900">
									{#if mediaKind === 'audio' && visual}
										{@render visual(previewDisplayOffsetMs, true, null, null, 0)}
									{:else}
										<canvas
											bind:this={snapshotCanvasElement}
											class="absolute inset-0 h-full w-full object-cover"
										></canvas>
										<video
											bind:this={previewVideoElement}
											src={previewVideoSrc}
											playsinline
											muted
											preload={previewVideoPreload}
											class="absolute inset-0 h-full w-full object-cover"
											style="opacity: {previewVideoFrameReady ? 1 : 0};"
											onloadedmetadata={handlePreviewVideoLoadedMetadata}
											onloadeddata={markPreviewFrameReadyIfSynced}
											onseeked={markPreviewFrameReadyIfSynced}
										></video>
									{/if}
								</div>
							</div>
							{#key previewTimeText}
								<div class="rounded-full bg-black/30 p-1 shadow-lg">
									<div
										class="flex h-5 items-center rounded-full px-2 text-[10px] font-medium text-slate-200 tabular-nums"
										style={`${OVERLAY_TEXT_SHADOW} --_t: '${previewTimeText}';`}
									>
										{previewTimeText}
									</div>
								</div>
							{/key}
						</div>
						<div class="relative h-1.5">
							<div class="absolute inset-0 rounded-full bg-black/35"></div>
							<div
								class="absolute inset-y-0 left-0 rounded-l-full bg-white/40 {seekLimitProgress >=
								100
									? 'rounded-r-full'
									: ''}"
								style="width: {seekLimitProgress}%;"
							></div>
							<div
								class="absolute inset-y-0 left-0 rounded-l-full bg-gradient-to-r from-indigo-950 to-indigo-700 {progress >=
								100
									? 'rounded-r-full'
									: ''}"
								style="width: {progress}%;"
							></div>
							{#if seekPreviewVisible && !draggingSeek && hoverPercent > progress && hoverPercent <= seekLimitProgress}
								<div
									class="absolute inset-y-0 z-10 bg-white/50 transition-opacity duration-200 ease-out"
									style="left: {progress}%; width: {Math.min(hoverPercent, seekLimitProgress) -
										progress}%; opacity: 1;"
								></div>
							{/if}
							<div
								class="absolute top-1/2 z-10 size-3 rounded-md bg-indigo-950 transition-transform duration-100 ease-linear"
								style="left: {progress}%; transform: translate(-50%, -50%) scale({seekBarActive
									? 1.5
									: 1});"
							></div>
							{#if durationMs > 0}
								{#each questionMarkers as marker (marker.id)}
									{@const position = clamp((marker.offsetMs / durationMs) * 100, 0, 100)}
									<div
										class={`pointer-events-none absolute top-1/2 h-4 w-0.5 -translate-x-1/2 -translate-y-1/2 rounded-full transition-opacity duration-200 ease-out ${markerTickClass(marker.state)}`}
										style="left: {position}%; opacity: {knowledgeChecksVisible ? 1 : 0};"
									></div>
								{/each}
							{/if}
							{#if seekLimitProgress < 100}
								<div
									class="absolute top-1/2 h-2.5 w-px -translate-x-1/2 -translate-y-1/2 rounded-full bg-white/65"
									style="left: {seekLimitProgress}%;"
								></div>
							{/if}
						</div>
					</div>
					<div
						class="relative mt-1.5 flex items-center gap-2 oa-mobile:static oa-mobile:mt-0 oa-mobile:gap-0"
					>
						<LectureVideoControlButton
							label={endedPlayback ? 'Restart' : paused ? 'Play' : 'Pause'}
							locked={questionControlsLocked}
							class="oa-mobile:absolute oa-mobile:top-1/2 oa-mobile:left-1/2 oa-mobile:-translate-1/2 oa-mobile:bg-black/40"
							onclick={togglePlayPause}
						>
							{#if endedPlayback}
								<RefreshOutline class="size-5 text-white" />
							{:else if paused}
								<PlaySolid class="size-6 translate-x-px text-white" />
							{:else}
								<PauseSolid class="size-6 text-white" />
							{/if}
						</LectureVideoControlButton>
						<div
							class="hidden shrink-0 items-center gap-1 rounded-full bg-black/30 p-1 sm:flex {questionControlsLocked
								? 'pointer-events-none invisible'
								: 'pointer-events-auto'}"
						>
							<button
								class="flex h-8 w-8 items-center justify-center rounded-full text-white transition-colors duration-200 hover:bg-white/10"
								onclick={(event: MouseEvent) => {
									event.stopPropagation();
									skipBy('skipBackward');
								}}
								onkeydown={(event) => event.stopPropagation()}
								aria-label="Skip backward 15 seconds (left arrow)"
							>
								<SkipBackwardIcon class="size-5" />
							</button>
							<button
								class="flex h-8 w-8 items-center justify-center rounded-full text-white transition-colors duration-200 hover:bg-white/10"
								onclick={(event: MouseEvent) => {
									event.stopPropagation();
									skipBy('skipForward');
								}}
								onkeydown={(event) => event.stopPropagation()}
								aria-label="Skip forward 15 seconds (right arrow)"
							>
								<SkipForwardIcon class="size-5" />
							</button>
						</div>
						<!-- svelte-ignore a11y_no_static_element_interactions -->
						<div
							class="relative shrink-0 rounded-full bg-black/30 p-1 oa-mobile:bg-transparent oa-mobile:p-0 {questionControlsLocked
								? 'pointer-events-none invisible'
								: 'pointer-events-auto'}"
							onmouseenter={() => {
								showVolumeSlider = true;
								if (volumeHideTimeout) clearTimeout(volumeHideTimeout);
							}}
							onmouseleave={() => {
								scheduleVolumeHide();
							}}
							onclick={(e: MouseEvent) => e.stopPropagation()}
						>
							<div
								class="flex h-8 items-center rounded-full transition-colors duration-200 ease-out hover:bg-white/10"
							>
								<button
									class="flex h-8 w-8 shrink-0 items-center justify-center text-white oa-mobile:size-10"
									onclick={(e: MouseEvent) => {
										e.stopPropagation();
										toggleMute();
									}}
									aria-label={muted || volume === 0 ? 'Unmute (m)' : 'Mute (m)'}
								>
									{#if muted || volume === 0}
										<VolumeMuteSolid class="size-5 text-white" />
									{:else if volume < 0.5}
										<VolumeDownSolid class="size-5 text-white" />
									{:else}
										<VolumeUpSolid class="size-5 text-white" />
									{/if}
								</button>
								<div
									class="flex h-8 items-center overflow-hidden transition-all duration-200 ease-out oa-mobile:hidden"
									style="width: {showVolumeSlider || draggingVolume
										? `${VOLUME_SLIDER_EXPANDED_WIDTH_PX}px`
										: '0px'};"
								>
									<div
										class="relative mr-3 h-8 w-16 cursor-pointer"
										role="slider"
										aria-label="Volume"
										aria-valuemin={0}
										aria-valuemax={100}
										aria-valuenow={Math.round(effectiveVolume * 100)}
										tabindex={0}
										onpointerdown={handleVolumePointerDown}
										onpointermove={handleVolumePointerMove}
										onpointerup={handleVolumePointerUp}
									>
										<div
											class="absolute top-1/2 h-1 -translate-y-1/2 rounded-full bg-white/25"
											style="left: {VOLUME_SLIDER_PADDING_PX}px; right: {VOLUME_SLIDER_PADDING_PX}px;"
										></div>
										<div
											class="absolute top-1/2 h-1 -translate-y-1/2 rounded-full bg-white"
											style="left: {VOLUME_SLIDER_PADDING_PX}px; width: {effectiveVolume *
												VOLUME_SLIDER_TRACK_WIDTH_PX}px;"
										></div>
										<div
											class="absolute top-1/2 rounded-full bg-white"
											style="left: {VOLUME_SLIDER_PADDING_PX +
												effectiveVolume *
													VOLUME_SLIDER_TRACK_WIDTH_PX}px; width: 10px; height: 10px; transform: translate(-50%, -50%);"
										></div>
									</div>
								</div>
							</div>
						</div>
						<div
							class="shrink-0 rounded-full bg-black/30 p-1 oa-mobile:bg-transparent oa-mobile:p-0 {questionControlsLocked
								? 'pointer-events-none invisible'
								: 'pointer-events-auto'}"
						>
							<button
								class="flex h-8 items-center rounded-full px-3 text-sm font-medium text-white tabular-nums hover:bg-white/10 oa-mobile:h-10 oa-mobile:px-1"
								style={`transition: background-color 0.2s; ${OVERLAY_TEXT_SHADOW}`}
								onclick={(e: MouseEvent) => {
									e.stopPropagation();
									showRemainingTime = !showRemainingTime;
								}}
								aria-label="Toggle remaining time"
							>
								{timeReadoutText}
							</button>
						</div>
						{#if !questionControlsLocked || isFullscreenSupported || captionsAvailable}
							<div
								class="relative ml-auto flex shrink-0 items-center gap-1 rounded-full bg-black/30 p-1 oa-mobile:absolute oa-mobile:top-1 oa-mobile:right-1 oa-mobile:bg-transparent"
							>
								{#if languageSwitchAvailable}
									<div
										class="relative flex h-8 w-8 items-center justify-center rounded-full text-white transition-colors duration-200 hover:bg-white/10 oa-mobile:size-10"
									>
										<LanguageOutline class="size-5 text-white" />
										<select
											class="absolute inset-0 cursor-pointer appearance-none opacity-0"
											value={languageCode}
											onclick={(event: MouseEvent) => event.stopPropagation()}
											onkeydown={(event) => event.stopPropagation()}
											onchange={(event) => onlanguagechange?.(event.currentTarget.value)}
											aria-label="Lesson language"
										>
											{#each languages as language (language.code)}
												<option value={language.code}>{language.name}</option>
											{/each}
										</select>
									</div>
								{/if}
								{#if captionsAvailable}
									<button
										class="flex h-8 w-8 items-center justify-center rounded-full text-white transition-colors duration-200 hover:bg-white/10 oa-mobile:size-10 {captionsEnabled
											? 'bg-white/15'
											: ''}"
										onclick={(event: MouseEvent) => {
											event.stopPropagation();
											toggleCaptions();
										}}
										onkeydown={(event) => event.stopPropagation()}
										aria-label={captionsEnabled ? 'Turn captions off' : 'Turn captions on'}
										aria-pressed={captionsEnabled}
									>
										{#if captionsEnabled}
											<CaptionSolid class="size-5 text-white" />
										{:else}
											<CaptionOutline class="size-5 text-white" />
										{/if}
									</button>
								{/if}
								{#if playbackRatePolicy && !questionControlsLocked}
									<button
										bind:this={playbackSpeedButtonElement}
										class="flex h-8 w-8 items-center justify-center rounded-full text-white transition-colors duration-200 hover:bg-white/10 oa-mobile:size-10 {showPlaybackSpeedMenu
											? 'bg-white/15'
											: ''}"
										onclick={(event: MouseEvent) => {
											event.stopPropagation();
											togglePlaybackSpeedMenu();
										}}
										onkeydown={(event) => event.stopPropagation()}
										aria-label={`Playback speed, ${formatPlaybackRate(playbackRate)}`}
										aria-haspopup="dialog"
										aria-expanded={showPlaybackSpeedMenu}
									>
										<CogOutline class="size-5 text-white" />
									</button>
									{#if showPlaybackSpeedMenu}
										<div
											bind:this={playbackSpeedMenuElement}
											class="pointer-events-auto absolute right-0 bottom-12 z-30 w-60 max-w-[calc(100vw-3rem)] rounded-xl bg-black/45 p-2 text-white shadow-lg backdrop-blur-sm sm:bottom-20 sm:w-64 sm:p-3 oa-mobile:top-11 oa-mobile:bottom-auto oa-mobile:bg-black/80"
											role="dialog"
											aria-label="Playback speed"
											tabindex={-1}
											onclick={(event: MouseEvent) => event.stopPropagation()}
											onkeydown={handlePlaybackSpeedMenuKeydown}
											transition:fade={{ duration: 120 }}
										>
											<div class="flex h-5 items-center justify-between">
												<div class="text-xs font-medium text-white/80">Playback speed</div>
												<div class="flex text-sm font-normal text-white/90">
													<span class="relative h-5 w-9 overflow-hidden">
														{#key playbackRate}
															<span
																class="absolute inset-0 text-right tabular-nums"
																in:fly={{ y: 10 * playbackRateDirection, duration: 150 }}
																out:fly={{ y: -10 * playbackRateDirection, duration: 150 }}
																>{formatPlaybackRateNumber(playbackRate)}</span
															>
														{/key}
													</span><span class="h-5 text-left">×</span>
												</div>
											</div>
											<div class="mt-2 flex items-center gap-2">
												<button
													class="flex size-8 shrink-0 items-center justify-center rounded-full bg-white/10 text-white transition hover:bg-white/20 disabled:cursor-not-allowed disabled:opacity-35"
													onclick={() => adjustPlaybackRate(-1)}
													disabled={playbackRate <= playbackRatePolicy.min}
													aria-label="Decrease playback speed"
												>
													<MinusOutline class="size-4" />
												</button>
												<input
													type="range"
													class="h-1.5 min-w-0 grow cursor-pointer appearance-none rounded-full bg-white/25 [&::-moz-range-thumb]:size-3 [&::-moz-range-thumb]:rounded-full [&::-moz-range-thumb]:border-0 [&::-moz-range-thumb]:bg-white [&::-moz-range-thumb]:transition-transform [&::-moz-range-thumb]:duration-150 [&::-moz-range-thumb:active]:scale-125 [&::-moz-range-thumb:hover]:scale-110 [&::-webkit-slider-thumb]:size-3 [&::-webkit-slider-thumb]:appearance-none [&::-webkit-slider-thumb]:rounded-full [&::-webkit-slider-thumb]:bg-white [&::-webkit-slider-thumb]:transition-transform [&::-webkit-slider-thumb]:duration-150 [&::-webkit-slider-thumb:active]:scale-125 [&::-webkit-slider-thumb:hover]:scale-110"
													min={playbackRatePolicy.min}
													max={playbackRatePolicy.max}
													step={playbackRatePolicy.step}
													value={sliderPlaybackRate.current}
													oninput={(event) => setPlaybackRate(Number(event.currentTarget.value))}
													aria-label="Playback speed"
												/>
												<button
													class="flex size-8 shrink-0 items-center justify-center rounded-full bg-white/10 text-white transition hover:bg-white/20 disabled:cursor-not-allowed disabled:opacity-35"
													onclick={() => adjustPlaybackRate(1)}
													disabled={playbackRate >= playbackRatePolicy.max}
													aria-label="Increase playback speed"
												>
													<PlusOutline class="size-4" />
												</button>
											</div>
											<div class="mt-2.5 grid grid-cols-5 gap-1.5">
												{#each playbackRatePresets as rate (rate)}
													<div class="flex flex-col items-center gap-1">
														<button
															class="w-full rounded-full bg-black/25 px-1 py-1.5 text-xs font-medium text-white tabular-nums transition hover:bg-black/40"
															onclick={() => setPlaybackRate(rate, { animateSlider: true })}
															aria-label={rate === 1
																? 'Normal playback speed'
																: `Set playback speed to ${formatPlaybackRate(rate)}`}
														>
															{formatPlaybackRate(rate)}
														</button>
														{#if rate === 1}
															<span class="hidden text-[10px] leading-none text-white/70 sm:block"
																>Normal</span
															>
														{/if}
													</div>
												{/each}
											</div>
										</div>
									{/if}
								{/if}
								{#if isFullscreenSupported}
									<button
										class="flex h-8 w-8 items-center justify-center rounded-full text-white transition-colors duration-200 hover:bg-white/10 oa-mobile:size-10"
										onclick={(event: MouseEvent) => {
											event.stopPropagation();
											toggleFullscreen();
										}}
										onkeydown={(event) => event.stopPropagation()}
										aria-label={isFullscreen ? 'Exit fullscreen' : 'Enter fullscreen'}
									>
										{#if isFullscreen}
											<CompressOutline class="size-5 text-white" />
										{:else}
											<ExpandOutline class="size-5 text-white" />
										{/if}
									</button>
								{/if}
							</div>
						{/if}
					</div>
				</div>
			</div>
		</div>
	{/if}
</div>

{#if subtitlesVisible}
	<!-- svelte-ignore a11y_no_noninteractive_tabindex (Allow keyboard scrolling of long captions.) -->
	<div
		onintrostart={() => (subtitlesExpanded = false)}
		onintroend={() => (subtitlesExpanded = true)}
		class="-mb-3 flex h-[calc(3lh+0.5rem)] flex-col overflow-y-auto px-3 py-1 text-center text-sm leading-[1.4] font-medium text-slate-700 sm:text-base oa-mobile:mb-0 oa-mobile:text-sm {landscape
			? 'oa-mobile:h-14 oa-mobile:pb-3'
			: 'oa-mobile:h-12'}"
		tabindex={0}
		role="region"
		aria-label="Lecture captions"
		transition:slide={{ duration: prefersReducedMotion.current ? 0 : 250 }}
	>
		<div dir="auto" class="m-auto w-full max-w-[64rem] shrink-0">
			{#if subtitleText != null}
				{subtitleText}
			{:else if !subtitlesCollapsed}
				{#each balancedCaptionLines as captionLine, idx (idx)}
					<div dir="auto">{captionLine}</div>
				{/each}
			{/if}
		</div>
	</div>
{/if}
