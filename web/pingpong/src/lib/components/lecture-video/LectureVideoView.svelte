<script module lang="ts">
	export type LectureVideoViewHandle = {
		refreshCheckSession: () => Promise<void>;
		skipCheck: () => Promise<boolean>;
		pauseForChatSubmit: () => Promise<void>;
		continueWatchingAfterChat: () => Promise<boolean>;
		getPlaybackPositionMs: () => number;
	};
</script>

<script lang="ts">
	import { isOpenAccessPage, openAccessFullscreen } from '#lib/stores/openAccess.ts';
	import { lectureChatBreakOffset } from '#lib/utils/lecture-chat-break.ts';
	import { browser } from '$app/env';
	import { beforeNavigate } from '$app/navigation';
	import type { Snippet } from 'svelte';
	import { createEventDispatcher, untrack } from 'svelte';
	import { onMount, tick } from 'svelte';
	import { SvelteMap, SvelteSet } from 'svelte/reactivity';
	import { prefersReducedMotion } from 'svelte/motion';
	import { slide } from 'svelte/transition';
	import * as api from '#lib/api.ts';
	import type {
		InteractiveLessonSession,
		InteractiveLessonSessionState,
		InteractiveLessonQuestionPrompt,
		InteractiveLessonQuestionMarker,
		InteractiveLessonContinuation,
		LectureVideoSession,
		LectureVideoSessionState,
		LectureVideoQuestionPrompt,
		LectureVideoQuestionMarker,
		LectureVideoContinuation,
		LessonInteractionHistoryItem
	} from '#lib/api.ts';
	import { hasVisiblePostAnswerFeedback } from '#lib/lectureVideoFeedback.ts';
	import { createLessonInteractionQueue } from '#lib/lessonInteractionQueue.ts';
	import { mergeQuestionOptions } from '#lib/utils/lecture-video.ts';
	import {
		ArchiveOutline,
		ChevronDownOutline,
		InfoCircleOutline,
		MessageDotsOutline,
		QuestionCircleOutline
	} from 'flowbite-svelte-icons';
	import { LECTURE_NARRATION_VOLUME_SCALE } from './audio-levels';
	import LectureVideoPlayer from './LectureVideoPlayer.svelte';
	import OpenAccessPanelHeader from './OpenAccessPanelHeader.svelte';
	import LectureVideoQuestionGallery from './LectureVideoQuestionGallery.svelte';
	import LectureVideoCompletedView from './LectureVideoCompletedView.svelte';

	type QuestionMarkerState = 'upcoming' | 'answered' | 'correct' | 'incorrect' | 'skipped';
	type QuestionPresentationRollbackState = {
		questionId: number;
		sessionState: LessonSessionState;
		subtitleText: string | null;
		offsetMs: number;
		shouldResumePlayback: boolean;
	};
	const MSG_LESSON_UPDATED = 'This video lesson was updated. Start a new lesson to continue.';
	const ERROR_CONTROLLER_LEASE_EXPIRED = 'controller_lease_expired';
	const CONTROL_RECOVERY_GRACE_MS = 1_000;
	const ACTIVE_PAGE_RECOVERY_DEBOUNCE_MS = 150;
	const COMPLETED_SEEK_TOLERANCE_MS = 2_000;
	const QUESTION_BOUNDARY_STALL_RETRY_MS = 16;
	const DEFAULT_MEDIA_ASPECT_RATIO = 16 / 9;
	const AUDIO_START_HOLD_MS = 500;
	const PLAYER_FRAME_CHROME_WIDTH = '1.625rem';
	type InitErrorAction = 'refresh' | null;
	type InitErrorState = {
		detail: string;
		action: InitErrorAction;
	};
	type LectureVideoSessionRefreshResult = 'refreshed' | 'lesson_updated' | 'failed';
	type LessonMode = 'lecture_video' | 'lecture_slides';
	type LessonSession = LectureVideoSession | InteractiveLessonSession;
	type LessonSessionState = LectureVideoSessionState | InteractiveLessonSessionState;
	type LessonQuestionPrompt = LectureVideoQuestionPrompt | InteractiveLessonQuestionPrompt;
	type LessonQuestionMarker = LectureVideoQuestionMarker | InteractiveLessonQuestionMarker;
	type LessonContinuation = LectureVideoContinuation | InteractiveLessonContinuation;
	type LessonInteractionPayload =
		api.LectureVideoInteractionRequest | api.InteractiveLessonLanguageChangedRequest;
	type AudioSegment = {
		src: string;
		startOffsetMs: number;
		endOffsetMs: number;
		durationMs: number;
	};
	type LectureVideoPlayerHandle = {
		setPlaybackPosition: (offsetMs: number) => void;
		play: () => Promise<void>;
		getChatBreakOffset: (positionMs: number) => number | null;
	};

	let {
		classId,
		threadId,
		lectureVideoSrc,
		captionsSrc = null,
		title = 'Lecture Video',
		canParticipate = true,
		groupArchived = false,
		lessonUpdated = false,
		showRefreshAction = true,
		showParticipantNotice = true,
		initialSession = null,
		chatAvailable = false,
		playerVolume = $bindable(1),
		playbackRate = $bindable(1),
		chat = undefined,
		statusAction = undefined,
		lessonMode = 'lecture_video',
		mediaKind = 'video',
		audioSegments = [],
		durationMsOverride = null,
		mediaAspectRatio = null,
		visual = undefined
	}: {
		classId: number;
		threadId: number;
		lectureVideoSrc: string;
		captionsSrc?: string | null;
		title?: string;
		canParticipate?: boolean;
		groupArchived?: boolean;
		lessonUpdated?: boolean;
		showRefreshAction?: boolean;
		showParticipantNotice?: boolean;
		initialSession?: LessonSession | null;
		chatAvailable?: boolean;
		playerVolume?: number;
		playbackRate?: number;
		chat?: Snippet<[boolean]>;
		statusAction?: Snippet;
		lessonMode?: LessonMode;
		mediaKind?: 'video' | 'audio';
		audioSegments?: AudioSegment[];
		durationMsOverride?: number | null;
		mediaAspectRatio?: number | null;
		visual?: Snippet<[number, boolean, HTMLMediaElement | null, number | null, number]>;
	} = $props();
	const dispatch = createEventDispatcher<{
		sessionchange: LessonSession;
		playbackresumed: void;
		narrationplaybackstarted: void;
		lessonupdated: void;
		checkclick: number;
		languagechange: void;
	}>();

	// --- Session state ---
	let controllerSessionId: string | null = $state(null);
	let controllerLeaseObservedAtMs: number | null = $state(null);
	let controllerLeaseDurationMs: number | null = $state(null);
	let sessionState: LessonSessionState = $state('playing');
	let stateVersion: number = $state(1);
	let currentQuestion: LessonQuestionPrompt | null = $state(null);
	let currentContinuation: LessonContinuation | null = $state(null);
	let answeredQuestions = new SvelteMap<
		number,
		{
			selectedOptionId: number;
			correctOptionId: number | null;
			options: { id: number; option_text: string; post_answer_text?: string | null }[];
			postAnswerText: string | null;
		}
	>();
	let checkOutcomes = new SvelteMap<number, string>();
	let allQuestions: { id: number; position: number; questionText: string; stopOffsetMs: number }[] =
		$state([]);
	let sessionQuestionMarkers: LessonQuestionMarker[] = $state([]);

	// --- Player state ---
	let videoElement: HTMLMediaElement | null = $state(null);
	let playerComponent: LectureVideoPlayerHandle | null = $state(null);
	let currentTimeMs: number = $state(0);
	let paused: boolean = $state(true);
	let videoAtEnd: boolean = $state(false);
	let subtitleText: string | null = $state(null);
	let playerDisabled: boolean = $state(false);
	let questionPlaybackLocked: boolean = $state(false);
	let questionPresentationVersion: number = $state(0);
	let furthestOffsetMs: number = $state(0);
	let timelineBypassEnabled: boolean = $state(false);
	let playbackRateMin: number | null = $state(null);
	let playbackRateMax: number | null = $state(null);
	let playbackRateStep: number | null = $state(null);
	let initialStartOffsetMs: number = $state(0);
	let videoReadyForPlayback: boolean = $state(false);
	let introNarrationPending: boolean = $state(false);
	let postAnswerNarrationPending: boolean = $state(false);
	let lectureContainerElement: HTMLDivElement | null = $state(null);

	// --- UI state ---
	let scrollToQuestionId: number | null = $state(null);
	let mediaColumnElement: HTMLDivElement | null = $state(null);
	let layoutElement: HTMLDivElement | null = $state(null);
	let questionContentHeight = $state(0);
	let mediaColumnHeight = $state(0);
	let layoutHeight = $state(0);
	let autoQuestionPanelPercent = $derived.by(() => {
		const availableHeight = isDesktopLayout ? mediaColumnHeight : layoutHeight;
		return availableHeight > 0 && questionContentHeight > 0
			? Math.max(20, Math.min(70, ((questionContentHeight + 2) / availableHeight) * 100))
			: 40;
	});
	let questionPanelPercent = $derived(autoQuestionPanelPercent);
	let resizingQuestions = $state(false);
	let captionsVisible = $state(false);
	let subtitlesExpanded = $state(false);
	let resizeStartY = 0;
	let resizeStartPercent = 40;
	let isDesktopLayout: boolean = $state(false);
	let compactPlayer = $derived(!isDesktopLayout && isOpenAccessPage());
	let panelPosition = $state<'closed' | 'split' | 'expanded'>('closed');
	let panelClosed = $derived(compactPlayer && panelPosition === 'closed');
	let layoutWidth = $state(0);
	let lessonPageHeight = $state(0);
	let sheetElement: HTMLDivElement | null = $state(null);
	let sheetSettling = $state(false);
	let settledPosition: 'closed' | 'split' | 'expanded' = 'closed';
	let sheetDragTop = $state<number | null>(null);
	let sideBySide = $derived(
		compactPlayer &&
			!groupArchived &&
			!lessonUpdated &&
			layoutWidth >= 560 &&
			layoutWidth > layoutHeight * 1.6
	);
	let wasSideBySide = false;
	let wasAsking = false;
	let panelOpenedByUser = false;
	let sheetSplitTop = $derived(Math.max(0, layoutHeight - lessonPageHeight));
	let sheetRestTop = $derived(
		panelPosition === 'closed' ? layoutHeight : panelPosition === 'expanded' ? 0 : sheetSplitTop
	);
	let sheetTop = $derived(sheetDragTop ?? sheetRestTop);

	let activeMobilePanel: 'checks' | 'chat' | null = $state('checks');
	let historyLoaded: boolean = $state(false);
	let historyInteractions: LessonInteractionHistoryItem[] = $state([]);
	let initError = $state<InitErrorState | null>(null);
	let sessionCleanupInFlight = false;
	let inputMediaAspectRatio = $derived(
		mediaAspectRatio && Number.isFinite(mediaAspectRatio) && mediaAspectRatio > 0
			? mediaAspectRatio
			: null
	);
	// Writable derived resets from slide-provided props and still accepts video metadata writes.
	let playerMediaAspectRatio: number | null = $derived(inputMediaAspectRatio);

	// Tracks which question we have already posted question_presented for
	// to avoid duplicate posts.
	let questionPresentedForId: number | null = $state(null);

	// While a seek interaction is awaiting the server, the local playhead and
	// currentQuestion disagree; suppress checkpoint auto-pause until it settles.
	let seekInteractionsInFlight = $state(0);

	// When resuming mid-session, seek video to this offset once it can play.
	let resumeOffsetOnCanPlay: number | null = $state(null);

	// Flag to suppress sending video_paused interaction for system-initiated pauses
	// (e.g. auto-pause at question timestamps).
	let suppressPauseInteraction = false;
	let suppressPlayInteraction = false;
	let cancelAudioStartHold: (() => void) | null = null;
	let ignorePauseEventUntilMs = 0;
	let playbackInteractionInFlight = false;
	let playbackSessionRefreshController: AbortController | null = null;
	// Playback pause/resume is latest-state telemetry, not a lossless event log.
	// While a sync is in flight, keep only the newest desired browser playback state.
	let latestPlaybackInteraction: {
		type: 'video_paused' | 'video_resumed';
		offsetMs: number;
	} | null = null;

	// --- Lease renewal ---
	let leaseInterval: ReturnType<typeof setInterval> | null = null;
	let leaseNetworkFailures = 0;
	const narrationAudioSrcById = new SvelteMap<number, Promise<string>>();
	const narrationObjectUrls = new SvelteSet<string>();
	const resolvedNarrationAudioSrcById = new SvelteMap<number, string>();
	let pendingNarrationCleanup: (() => void) | null = null;
	let pendingNarrationCompletion: (() => void) | null = null;
	let pendingNarrationChatAbort: (() => void) | null = null;
	let currentNarrationAudio: HTMLAudioElement | null = null;
	let narrationPlaybackGeneration = 0;
	let questionBoundaryTimer: ReturnType<typeof setTimeout> | null = null;
	let pendingVideoRetryCleanup: (() => void) | null = null;
	let manualPlaybackTarget: 'video' | 'narration' | null = $state(null);
	let answerSubmissionInFlight = $state(false);
	let autoContinueInFlight = $state(false);
	let autoContinueFailed = $state(false);
	let expiredControlRecoveryInFlight = $state(false);
	let lessonLanguages: api.LectureSlideLanguage[] = $state([]);
	let lessonLanguageCode: string | null = $state(null);
	let languageChangeInFlight = $state(false);
	let controllerAcquireInFlight = $state(false);
	let acquireControllerSessionInFlight: Promise<LessonSession | null> | null = null;
	let controllerAcquireGeneration = 0;
	let activePageRecoveryTimer: ReturnType<typeof setTimeout> | null = null;
	let initErrorCanRefresh = $derived(showRefreshAction && initError?.action === 'refresh');
	let narrationVolume = $derived(
		((currentQuestion as LessonQuestionPrompt | null)?.type === 'open_ended'
			? Math.max(playerVolume, 0.5)
			: playerVolume) * LECTURE_NARRATION_VOLUME_SCALE
	);
	let safePlayerMediaAspectRatio = $derived(playerMediaAspectRatio ?? DEFAULT_MEDIA_ASPECT_RATIO);
	let captionHeight = $derived(sideBySide ? '3.5rem' : compactPlayer ? '3rem' : '4.5rem');
	// Widens past its minimum to meet a slide that already fills the height.
	let sidePanelWidth = $derived.by(() => {
		const reserved = `${captionsVisible ? captionHeight : '0px'} - ${showStandaloneContinue ? '3.5rem' : '0px'}`;
		const slideWidth = `(${layoutHeight}px - ${reserved}) * ${safePlayerMediaAspectRatio}`;
		return `max(max(34%, 20rem) + var(--oa-inset-right, 0px), min(50%, 100% - var(--oa-inset-left, 0px) - ${slideWidth}))`;
	});
	let sheetStyle = $derived(
		!compactPlayer
			? undefined
			: sideBySide
				? `width: ${sidePanelWidth}; top: 0; transform: translateX(${panelClosed ? '100%' : '0'});`
				: `width: 100%; top: ${Math.min(sheetTop, sheetSplitTop)}px; transform: translateY(${Math.max(0, sheetTop - sheetSplitTop)}px);`
	);
	let playerFrameStyle = $derived(
		`--lecture-player-min-height: ${compactPlayer ? '4rem' : '8rem'}; --lecture-media-aspect-ratio: ${safePlayerMediaAspectRatio}; --lecture-player-frame-chrome: ${compactPlayer ? '0px' : PLAYER_FRAME_CHROME_WIDTH}; --lecture-subtitle-height: ${captionsVisible ? captionHeight : '0px'};`
	);
	function shouldShowContinuePrompt(): boolean {
		return (
			(sessionState === 'awaiting_post_answer_resume' &&
				!postAnswerNarrationPending &&
				!autoContinueInFlight &&
				hasVisiblePostAnswerFeedback(currentContinuation)) ||
			autoContinueFailed
		);
	}

	let continuePromptProps = $derived({
		showContinue: shouldShowContinuePrompt(),
		continueDisabled: !canParticipate || postAnswerNarrationPending || autoContinueInFlight,
		oncontinue: requestContinue
	});
	function hasVisibleQuestionPrompt(state: LessonSessionState): boolean {
		return state === 'awaiting_answer' || state === 'awaiting_post_answer_resume';
	}

	function isCompletedSession(state: LessonSessionState): boolean {
		return state === 'completed';
	}

	function allowsPlaybackInteraction(state: LessonSessionState): boolean {
		return state === 'playing' || state === 'completed';
	}

	function isDefinedNumber(id: number | null | undefined): id is number {
		return id != null;
	}

	function getActiveQuestionIds(
		locked: boolean,
		question: LessonQuestionPrompt | null,
		continuation: LessonContinuation | null
	): number[] | null {
		if (!locked || !question) {
			return null;
		}

		return [question.id, continuation?.next_question?.id].filter(isDefinedNumber);
	}

	// --- Derived ---
	let questionMarkers = $derived.by(() => {
		const markerOffsets = allQuestions.map((question) => ({
			id: question.id,
			offsetMs: question.stopOffsetMs
		}));
		for (const marker of sessionQuestionMarkers) {
			const existingMarker = markerOffsets.find((item) => item.id === marker.id);
			if (existingMarker) {
				existingMarker.offsetMs = marker.stop_offset_ms;
			} else {
				markerOffsets.push({ id: marker.id, offsetMs: marker.stop_offset_ms });
			}
		}

		return markerOffsets
			.sort((a, b) => a.offsetMs - b.offsetMs)
			.map(({ id, offsetMs }) => {
				const answer = answeredQuestions.get(id);
				const checkOutcome = checkOutcomes.get(id);
				const state: QuestionMarkerState =
					checkOutcome === 'passed'
						? 'correct'
						: checkOutcome === 'skipped'
							? 'skipped'
							: answer == null
								? 'upcoming'
								: answer.correctOptionId == null
									? 'answered'
									: answer.selectedOptionId === answer.correctOptionId
										? 'correct'
										: 'incorrect';
				return {
					id,
					offsetMs,
					label: 'Learning Check',
					state
				};
			});
	});
	let playbackLocked = $derived(playerDisabled || questionPlaybackLocked);
	let usesAudioSegmentBoundaries = $derived(mediaKind === 'audio' && audioSegments.length > 0);
	let playbackInteractionAllowed = $derived(allowsPlaybackInteraction(sessionState));
	let hasQuestionPrompt = $derived(hasVisibleQuestionPrompt(sessionState));
	let isCompleted = $derived(isCompletedSession(sessionState));
	let completedPlaybackReachedEnd = $derived(
		durationMsOverride == null ||
			durationMsOverride <= 0 ||
			furthestOffsetMs >= durationMsOverride - COMPLETED_SEEK_TOLERANCE_MS
	);
	let visibleCurrentQuestion = $derived(
		hasQuestionPrompt && (currentQuestion as LessonQuestionPrompt | null)?.type !== 'open_ended'
			? (currentQuestion as LessonQuestionPrompt | null)
			: null
	);
	let showQuestionGallery = $derived(!introNarrationPending && visibleCurrentQuestion !== null);
	let visualQuestionBoundaryMs = $derived.by(() => {
		const question: LessonQuestionPrompt | null = currentQuestion;
		return lessonMode === 'lecture_slides' && questionPlaybackLocked && question
			? question.stop_offset_ms
			: null;
	});
	let questionReviewPlaybackAllowed = $derived(
		hasQuestionPrompt && questionPlaybackLocked && currentQuestion != null && !playerDisabled
	);
	let questionReviewSeekLimitMs = $derived.by(() => {
		const question: LessonQuestionPrompt | null = currentQuestion;
		return questionReviewPlaybackAllowed && question && !timelineBypassEnabled
			? question.stop_offset_ms
			: null;
	});

	let playerInteractionDisabled = $derived(
		!canParticipate || (playbackLocked && !questionReviewPlaybackAllowed)
	);
	let hasMobileChecksPanel = $derived(
		compactPlayer || showQuestionGallery || (isCompleted && !canParticipate)
	);
	let showStandaloneContinue = $derived.by(
		() =>
			continuePromptProps.showContinue &&
			(!showQuestionGallery || panelClosed || (compactPlayer && activeMobilePanel === 'chat'))
	);
	let captionRepeatsQuestion = $derived.by(
		() =>
			compactPlayer &&
			subtitleText != null &&
			subtitleText.trim() === currentQuestion?.question_text.trim()
	);
	let hasMobileChatPanel = $derived(chatAvailable);
	let activeQuestionIds = $derived(
		isCompleted
			? null
			: getActiveQuestionIds(questionPlaybackLocked, currentQuestion, currentContinuation)
	);

	let playbackRequiresManualStart = $derived(
		canParticipate &&
			(manualPlaybackTarget != null ||
				(!controllerSessionId &&
					!controllerAcquireInFlight &&
					!expiredControlRecoveryInFlight &&
					videoReadyForPlayback &&
					paused &&
					playbackInteractionAllowed &&
					!playbackLocked))
	);

	function appendAnswerToHistory(
		question: NonNullable<typeof currentQuestion>,
		selectedOptionId: number,
		correctOptionId: number | null,
		postAnswerText: string | null
	) {
		const eventIndex = (historyInteractions.at(-1)?.event_index ?? 0) + 1;
		historyInteractions = [
			...historyInteractions,
			{
				event_index: eventIndex,
				event_type: 'answer_submitted',
				actor_name: 'Me',
				question_id: question.id,
				question_text: question.question_text,
				question_options: question.options.map((option) => ({
					id: option.id,
					option_text: option.option_text,
					post_answer_text:
						option.id === selectedOptionId
							? (option.post_answer_text ?? postAnswerText ?? null)
							: null
				})),
				correct_option_id: correctOptionId,
				option_id: selectedOptionId,
				option_text:
					question.options.find((option) => option.id === selectedOptionId)?.option_text ?? null,
				offset_ms: null,
				from_offset_ms: null,
				to_offset_ms: null,
				created: new Date().toISOString()
			}
		];
	}

	function isVideoAtEnd(media: HTMLMediaElement | null = videoElement): boolean {
		return !!(
			media &&
			(media.ended ||
				(Number.isFinite(media.duration) &&
					media.duration > 0 &&
					media.currentTime >= media.duration - 0.05))
		);
	}

	function stopNarrationPlayback() {
		narrationPlaybackGeneration += 1;
		pendingNarrationCleanup?.();
		pendingNarrationCleanup = null;
		currentNarrationAudio?.pause();
		currentNarrationAudio = null;
	}

	function completePendingNarration() {
		const complete = pendingNarrationCompletion;
		pendingNarrationCompletion = null;
		pendingNarrationChatAbort = null;
		complete?.();
	}

	function cancelPendingNarration() {
		stopNarrationPlayback();
		pendingNarrationCompletion = null;
		pendingNarrationChatAbort = null;
	}

	function abortNarrationPlaybackForChatSubmit() {
		stopNarrationPlayback();
		const abort = pendingNarrationChatAbort ?? pendingNarrationCompletion;
		pendingNarrationCompletion = null;
		pendingNarrationChatAbort = null;
		abort?.();
		clearPendingVideoRetry();
	}

	function trackQuestion(
		question: Pick<LessonQuestionPrompt, 'id' | 'question_text' | 'stop_offset_ms'> | null
	) {
		if (!question || allQuestions.some(({ id }) => id === question.id)) {
			return;
		}

		allQuestions = [
			...allQuestions,
			{
				id: question.id,
				position: allQuestions.length + 1,
				questionText: question.question_text,
				stopOffsetMs: question.stop_offset_ms
			}
		];
	}

	function clearQuestionScrollTarget() {
		scrollToQuestionId = null;
	}

	$effect(() => {
		if (playbackLocked && videoElement && !videoElement.paused) {
			suppressPauseInteraction = true;
			videoElement.pause();
		}
	});

	$effect(() => {
		applyPendingResumeOffset();
	});

	$effect(() => {
		if (currentNarrationAudio) {
			currentNarrationAudio.volume = narrationVolume;
		}
	});

	$effect(() => {
		if (currentNarrationAudio) {
			currentNarrationAudio.playbackRate = playbackRate;
		}
	});

	$effect(() => {
		scheduleQuestionBoundary();
		return clearQuestionBoundaryTimer;
	});

	$effect(() => {
		if (sessionState !== 'completed' || !leaseInterval || canParticipate) return;

		clearInterval(leaseInterval);
		leaseInterval = null;
	});

	// =========================================================================
	// Lifecycle
	// =========================================================================

	onMount(() => {
		void initSession();
		if (lessonMode === 'lecture_slides') void loadLessonLanguages();
		window.addEventListener('beforeunload', handleBeforeUnload);
		const handleActivePageRecovery = (event: Event) => {
			if (document.visibilityState === 'hidden') return;
			const force =
				event.type === 'pageshow' &&
				'persisted' in event &&
				(event as PageTransitionEvent).persisted === true;
			scheduleActivePageRecovery({ force });
		};
		document.addEventListener('visibilitychange', handleActivePageRecovery);
		window.addEventListener('pageshow', handleActivePageRecovery);
		window.addEventListener('focus', handleActivePageRecovery);

		return () => {
			if (activePageRecoveryTimer) {
				clearTimeout(activePageRecoveryTimer);
				activePageRecoveryTimer = null;
			}
			window.removeEventListener('beforeunload', handleBeforeUnload);
			document.removeEventListener('visibilitychange', handleActivePageRecovery);
			window.removeEventListener('pageshow', handleActivePageRecovery);
			window.removeEventListener('focus', handleActivePageRecovery);
			void cleanupLectureVideoSession({ postPause: true, releaseControl: true });
			revokeNarrationResources();
		};
	});

	beforeNavigate(({ shallow, type }) => {
		if (shallow && type === 'goto') return;

		void cleanupLectureVideoSession({ postPause: true, releaseControl: true });
	});

	$effect(() => {
		if (!browser) return;

		const mediaQuery = window.matchMedia(
			isOpenAccessPage()
				? '(width >= 900px) and ((height >= 500px) or (not (pointer: coarse)))'
				: '(min-width: 900px)'
		);
		const updateLayout = () => {
			isDesktopLayout = mediaQuery.matches;
		};

		updateLayout();
		mediaQuery.addEventListener('change', updateLayout);

		return () => {
			mediaQuery.removeEventListener('change', updateLayout);
		};
	});

	$effect(() => {
		if (showQuestionGallery && hasMobileChecksPanel) {
			panelPosition = 'split';
			activeMobilePanel = 'checks';
			return;
		}
		if (hasMobileChatPanel) {
			activeMobilePanel = 'chat';
			return;
		}
		activeMobilePanel = hasMobileChecksPanel ? 'checks' : hasMobileChatPanel ? 'chat' : null;
	});

	$effect(() => {
		if (
			sessionState === 'awaiting_post_answer_resume' &&
			currentContinuation?.post_answer_text?.trim() &&
			!postAnswerNarrationPending &&
			subtitlesExpanded
		) {
			showQuestionGallery = false;
		}
	});

	// Lessons start on the slide alone; learning checks open the panel and then put it away.
	$effect(() => {
		const landscape = sideBySide;
		const asking = hasQuestionPrompt;
		untrack(() => {
			if (landscape !== wasSideBySide) {
				panelPosition = asking || panelOpenedByUser ? 'split' : 'closed';
				settledPosition = panelPosition;
			} else if (compactPlayer && wasAsking && !asking && !panelOpenedByUser) {
				panelPosition = 'closed';
			}
			wasSideBySide = landscape;
			wasAsking = asking;
		});
	});

	$effect.pre(() => {
		if (panelPosition === settledPosition) return;
		settledPosition = panelPosition;
		sheetSettling = true;
		setTimeout(() => (sheetSettling = false), 350);
	});

	$effect(() => {
		if (!panelClosed) return;
		panelOpenedByUser = false;
		const focused = document.activeElement;
		if (focused instanceof HTMLElement && sheetElement?.contains(focused)) focused.blur();
	});

	function dragSheet(deltaY: number) {
		sheetSettling = false;
		sheetDragTop = Math.max(0, Math.min(layoutHeight, sheetRestTop + deltaY));
	}

	function releaseSheet(velocityY: number) {
		if (sheetDragTop == null) return;
		const landing = sheetDragTop + velocityY * 180;
		const position =
			landing < sheetSplitTop / 2
				? 'expanded'
				: landing > sheetSplitTop + (layoutHeight - sheetSplitTop) * 0.4
					? 'closed'
					: 'split';
		sheetSettling = true;
		sheetDragTop = null;

		if (position !== panelPosition) panelPosition = position;
		else setTimeout(() => (sheetSettling = false), 350);
	}

	function openPanel(panel: 'checks' | 'chat') {
		activeMobilePanel = panel;
		if (panelPosition !== 'closed') return;
		panelPosition = 'split';
		panelOpenedByUser = true;
	}

	function resizeQuestions(event: PointerEvent) {
		const divider = event.currentTarget as HTMLElement;
		if (!divider.hasPointerCapture(event.pointerId)) return;
		const container = isDesktopLayout ? mediaColumnElement : layoutElement;
		if (!container) return;
		const height = container.getBoundingClientRect().height;
		if (height <= 0) return;

		questionPanelPercent = Math.max(
			20,
			Math.min(70, resizeStartPercent - ((event.clientY - resizeStartY) / height) * 100)
		);
	}

	function resizeQuestionsWithKeyboard(event: KeyboardEvent) {
		if (!['ArrowUp', 'ArrowDown', 'Home', 'End'].includes(event.key)) return;
		event.preventDefault();
		const step = event.shiftKey ? 10 : 5;
		questionPanelPercent =
			event.key === 'Home'
				? 20
				: event.key === 'End'
					? 70
					: Math.max(
							20,
							Math.min(70, questionPanelPercent + (event.key === 'ArrowUp' ? step : -step))
						);
	}

	function mobileSegmentClass(panel: 'checks' | 'chat'): string {
		return `rounded-xl px-4 py-1 text-sm font-medium transition-colors ${
			activeMobilePanel === panel
				? 'bg-white text-slate-950 shadow-sm'
				: 'text-slate-600 hover:text-slate-900'
		}`;
	}

	// =========================================================================
	// Session helpers
	// =========================================================================

	function resetState() {
		controllerSessionId = null;
		clearControllerLease();
		sessionState = 'playing';
		stateVersion = 1;
		currentQuestion = null;
		showQuestionGallery = false;
		currentContinuation = null;
		answeredQuestions.clear();
		checkOutcomes.clear();
		allQuestions = [];
		sessionQuestionMarkers = [];
		currentTimeMs = 0;
		paused = true;
		subtitleText = null;
		playerDisabled = false;
		questionPlaybackLocked = false;
		furthestOffsetMs = 0;
		timelineBypassEnabled = false;
		initialStartOffsetMs = 0;
		videoReadyForPlayback = false;
		introNarrationPending = false;
		postAnswerNarrationPending = false;
		playerVolume = 1;
		historyLoaded = false;
		historyInteractions = [];
		initError = null;
		questionPresentedForId = null;
		seekInteractionsInFlight = 0;
		resumeOffsetOnCanPlay = null;
		suppressPauseInteraction = false;
		suppressPlayInteraction = false;
		ignorePauseEventUntilMs = 0;
		playbackInteractionInFlight = false;
		playbackSessionRefreshController?.abort();
		playbackSessionRefreshController = null;
		latestPlaybackInteraction = null;
		revokeNarrationResources();
		clearPendingVideoRetry();
		answerSubmissionInFlight = false;
		autoContinueInFlight = false;
		autoContinueFailed = false;
		expiredControlRecoveryInFlight = false;
		controllerAcquireInFlight = false;
		acquireControllerSessionInFlight = null;
		controllerAcquireGeneration += 1;
		if (activePageRecoveryTimer) {
			clearTimeout(activePageRecoveryTimer);
			activePageRecoveryTimer = null;
		}
	}

	function clearControllerLease() {
		controllerLeaseObservedAtMs = null;
		controllerLeaseDurationMs = null;
	}

	function setControllerLease(leaseDurationMs?: number | null) {
		if (leaseDurationMs != null && leaseDurationMs > 0) {
			controllerLeaseObservedAtMs = Date.now();
			controllerLeaseDurationMs = leaseDurationMs;
			return;
		}

		controllerLeaseObservedAtMs = null;
		controllerLeaseDurationMs = null;
	}

	function scheduleActivePageRecovery({ force = false }: { force?: boolean } = {}) {
		if (activePageRecoveryTimer) {
			clearTimeout(activePageRecoveryTimer);
		}
		activePageRecoveryTimer = setTimeout(() => {
			activePageRecoveryTimer = null;
			void recoverExpiredControl({ force });
		}, ACTIVE_PAGE_RECOVERY_DEBOUNCE_MS);
	}

	function revokeNarrationResources() {
		for (const objectUrl of narrationObjectUrls) {
			URL.revokeObjectURL(objectUrl);
		}
		narrationObjectUrls.clear();
		narrationAudioSrcById.clear();
		resolvedNarrationAudioSrcById.clear();
		cancelPendingNarration();
	}

	function clearPendingVideoRetry() {
		pendingVideoRetryCleanup?.();
		pendingVideoRetryCleanup = null;
		manualPlaybackTarget = null;
	}

	function maybeAutoContinueAfterPostAnswer() {
		if (currentQuestion?.type === 'open_ended') return;
		void requestContinue();
	}

	function pausePostAnswerNarrationForChatSubmit() {
		playerDisabled = false;
		postAnswerNarrationPending = false;
		if (!hasVisiblePostAnswerFeedback(currentContinuation)) {
			autoContinueFailed = true;
		}
	}

	function beginPostAnswerNarration(narrationId: number) {
		subtitleText = currentContinuation?.post_answer_text || null;
		playerDisabled = true;
		postAnswerNarrationPending = true;
		void playNarration(
			narrationId,
			() => {
				playerDisabled = false;
				postAnswerNarrationPending = false;
				maybeAutoContinueAfterPostAnswer();
			},
			pausePostAnswerNarrationForChatSubmit
		);
	}

	function pauseVideoForAnswerSubmission() {
		clearPendingVideoRetry();
		if (!videoElement || videoElement.paused) return;

		suppressPauseInteraction = true;
		paused = true;
		videoElement.pause();
	}

	function queueVideoRetry() {
		manualPlaybackTarget = 'video';
	}

	function queueNarrationRetry() {
		manualPlaybackTarget = 'narration';
	}

	async function refreshLesson() {
		if (!browser) return;
		await initSession();
	}

	function actionForErrorResponse(
		status: number,
		detail?: string | null,
		defaultAction: InitErrorAction = 'refresh'
	): InitErrorAction {
		if (detail === MSG_LESSON_UPDATED) {
			return null;
		}
		if (status === 409) {
			return 'refresh';
		}
		if (status === 422) {
			return null;
		}
		return defaultAction;
	}

	function setInitError(detail: string, action: InitErrorAction) {
		initError = { detail, action };
		if (detail === MSG_LESSON_UPDATED) {
			dispatch('lessonupdated');
		}
	}

	function failClosedControl(
		detail?: string | null,
		{ action }: { action?: InitErrorAction } = {}
	) {
		if (leaseInterval) {
			clearInterval(leaseInterval);
			leaseInterval = null;
		}

		clearPendingVideoRetry();
		resumeOffsetOnCanPlay = null;
		cancelPendingNarration();
		answerSubmissionInFlight = false;
		autoContinueInFlight = false;
		playbackSessionRefreshController?.abort();
		playbackSessionRefreshController = null;
		latestPlaybackInteraction = null;

		if (videoElement && !videoElement.paused) {
			suppressPauseInteraction = true;
			videoElement.pause();
		}

		controllerSessionId = null;
		clearControllerLease();
		playerDisabled = true;
		const resolvedDetail =
			detail ||
			'The video stopped because this tab is no longer connected. Refresh the lesson to continue.';
		setInitError(
			resolvedDetail,
			action ?? (resolvedDetail === MSG_LESSON_UPDATED ? null : 'refresh')
		);
	}

	function failClosedOnConflict(expanded: {
		$status: number;
		error: { detail?: string; error_code?: string } | null;
	}): boolean {
		if (expanded.$status !== 409) {
			return false;
		}

		failClosedControl(expanded.error?.detail, {
			action: actionForErrorResponse(expanded.$status, expanded.error?.detail)
		});
		return true;
	}

	function isControllerLeaseExpiredError(expanded: {
		$status: number;
		error: { error_code?: string } | null;
	}): boolean {
		return (
			expanded.$status === 409 && expanded.error?.error_code === ERROR_CONTROLLER_LEASE_EXPIRED
		);
	}

	function lectureSlideInteractionPayload(
		payload: LessonInteractionPayload
	): api.InteractiveLessonInteractionRequest {
		switch (payload.type) {
			case 'question_presented':
			case 'answer_submitted':
			case 'language_changed':
				return payload;
			case 'video_paused':
				return { ...payload, type: 'lesson_paused' };
			case 'video_resumed':
				return { ...payload, type: 'lesson_resumed' };
			case 'video_seeked':
				return { ...payload, type: 'lesson_seeked' };
			case 'video_ended':
				return { ...payload, type: 'lesson_ended' };
			default: {
				const unknownPayload = payload as { type: string };
				if (unknownPayload.type.startsWith('video_')) {
					console.warn(`Unhandled lecture slide interaction type: ${unknownPayload.type}`);
				}
				return unknownPayload as api.InteractiveLessonInteractionRequest;
			}
		}
	}

	function responseSession(expanded: {
		data?: {
			lecture_video_session?: LectureVideoSession | null;
			interactive_lesson_session?: InteractiveLessonSession | null;
		} | null;
	}): LessonSession | null {
		return lessonMode === 'lecture_slides'
			? (expanded.data?.interactive_lesson_session ?? null)
			: (expanded.data?.lecture_video_session ?? null);
	}

	function applyResponseSession(
		expanded: {
			data?: {
				lecture_video_session?: LectureVideoSession | null;
				interactive_lesson_session?: InteractiveLessonSession | null;
			} | null;
		},
		fallbackMessage = 'We could not update your lesson progress. Refresh the lesson to continue.'
	): LessonSession | null {
		const session = responseSession(expanded);
		if (!session) {
			failClosedControl(fallbackMessage);
			return null;
		}
		applySession(session);
		return session;
	}

	const postLessonInteraction = createLessonInteractionQueue({
		getControllerSessionId: () => controllerSessionId,
		getStateVersion: () => stateVersion,
		setStateVersion: (version) => (stateVersion = version),
		getResponseVersion: (expanded) =>
			expanded.error ? null : (responseSession(expanded)?.state_version ?? null),

		send: async (payload: LessonInteractionPayload) =>
			lessonMode === 'lecture_slides'
				? api.expandResponse(
						await api.postLectureSlideInteraction(
							fetch,
							classId,
							threadId,
							lectureSlideInteractionPayload(payload)
						)
					)
				: api.expandResponse(
						await api.postLectureVideoInteraction(
							fetch,
							classId,
							threadId,
							payload as api.LectureVideoInteractionRequest
						)
					)
	});

	async function acquireLessonControl() {
		return lessonMode === 'lecture_slides'
			? api.expandResponse(await api.acquireLectureSlideControl(fetch, classId, threadId))
			: api.expandResponse(await api.acquireLectureVideoControl(fetch, classId, threadId));
	}

	async function releaseLessonControl(sessionId: string) {
		return lessonMode === 'lecture_slides'
			? api.releaseLectureSlideControl(fetch, classId, threadId, sessionId)
			: api.releaseLectureVideoControl(fetch, classId, threadId, sessionId);
	}

	async function renewLessonControl(sessionId: string) {
		return lessonMode === 'lecture_slides'
			? api.expandResponse(await api.renewLectureSlideControl(fetch, classId, threadId, sessionId))
			: api.expandResponse(await api.renewLectureVideoControl(fetch, classId, threadId, sessionId));
	}

	async function refreshLectureVideoSession(
		controllerSessionIdForRequest: string
	): Promise<LectureVideoSessionRefreshResult> {
		playbackSessionRefreshController?.abort();
		const refreshController = new AbortController();
		playbackSessionRefreshController = refreshController;
		try {
			const response = await api.getThread(
				fetch,
				classId,
				threadId,
				controllerSessionIdForRequest,
				refreshController.signal
			);
			const expanded = api.expandResponse(response);
			if (
				refreshController.signal.aborted ||
				controllerSessionId !== controllerSessionIdForRequest
			) {
				return 'failed';
			}

			if (expanded.error) {
				return 'failed';
			}
			if (
				lessonMode === 'lecture_video' &&
				expanded.data.lecture_video_matches_assistant === false
			) {
				failClosedControl(MSG_LESSON_UPDATED, { action: null });
				return 'lesson_updated';
			}

			const refreshedSession = responseSession(expanded);
			if (!refreshedSession) {
				console.warn('Lesson refresh response did not include a session.');
				return 'refreshed';
			}

			applySession(refreshedSession);
			return 'refreshed';
		} catch (error) {
			if (error instanceof DOMException && error.name === 'AbortError') {
				return 'failed';
			}
			return 'failed';
		} finally {
			if (playbackSessionRefreshController === refreshController) {
				playbackSessionRefreshController = null;
			}
		}
	}

	function queuePlaybackInteraction(type: 'video_paused' | 'video_resumed') {
		if (!controllerSessionId || !playbackInteractionAllowed) {
			return;
		}

		latestPlaybackInteraction = {
			type,
			offsetMs: Math.round(currentTimeMs)
		};

		if (!playbackInteractionInFlight) {
			void drainPlaybackInteractionQueue();
		}
	}

	async function drainPlaybackInteractionQueue() {
		if (playbackInteractionInFlight) {
			return;
		}

		playbackInteractionInFlight = true;
		try {
			while (latestPlaybackInteraction) {
				const interaction = latestPlaybackInteraction;
				latestPlaybackInteraction = null;

				const interactionControllerSessionId = controllerSessionId;
				if (!interactionControllerSessionId || !playbackInteractionAllowed) {
					// Playback telemetry is only meaningful while video playback is active.
					// If the session moved into a question/completion state, drop the stale desired state.
					return;
				}

				try {
					const expanded = await postLessonInteraction({
						type: interaction.type,
						controller_session_id: interactionControllerSessionId,
						expected_state_version: stateVersion,
						idempotency_key: crypto.randomUUID(),
						offset_ms: interaction.offsetMs
					});
					if (controllerSessionId !== interactionControllerSessionId) {
						return;
					}

					if (expanded.$status === 409) {
						if (expanded.error?.detail === MSG_LESSON_UPDATED) {
							failClosedControl(expanded.error.detail, { action: null });
							return;
						}
						const refreshResult = await refreshLectureVideoSession(interactionControllerSessionId);
						if (refreshResult === 'lesson_updated') {
							return;
						}
						if (refreshResult === 'failed') {
							if (controllerSessionId !== interactionControllerSessionId) {
								return;
							}
							failClosedControl(
								'This lesson changed while you were watching. Refresh the lesson to continue.'
							);
							return;
						}
						continue;
					}
					if (expanded.error) {
						failClosedControl(
							expanded.error.detail ||
								'We could not save your video progress. Refresh the lesson to continue.',
							{
								action: actionForErrorResponse(expanded.$status, expanded.error.detail)
							}
						);
						return;
					}

					applyResponseSession(
						expanded,
						'We could not save your video progress. Refresh the lesson to continue.'
					);
				} catch (error) {
					if (controllerSessionId !== interactionControllerSessionId) {
						return;
					}
					failClosedControl(error instanceof Error ? error.message : String(error));
					return;
				}
			}
		} finally {
			playbackInteractionInFlight = false;
			if (latestPlaybackInteraction) {
				// A new desired playback state may arrive while an earlier attempt exits early.
				// Restart once after releasing the in-flight guard so that latest state is not stranded.
				void drainPlaybackInteractionQueue();
			}
		}
	}

	function holdAudioStart(): Promise<boolean> {
		cancelAudioStartHold?.();
		return new Promise((resolve) => {
			const timeout = setTimeout(() => {
				cancelAudioStartHold = null;
				resolve(true);
			}, AUDIO_START_HOLD_MS);
			cancelAudioStartHold = () => {
				clearTimeout(timeout);
				cancelAudioStartHold = null;
				resolve(false);
			};
		});
	}

	async function tryPlayVideo({
		suppressInteractionPost = false,
		queueRetryOnFailure = false
	}: {
		suppressInteractionPost?: boolean;
		queueRetryOnFailure?: boolean;
	} = {}): Promise<boolean> {
		if (!videoElement) {
			return false;
		}

		if (suppressInteractionPost) {
			suppressPlayInteraction = true;
		}

		try {
			if (mediaKind === 'audio' && currentTimeMs === 0) {
				const held = await holdAudioStart();
				if (!held || !videoElement) {
					if (suppressInteractionPost) {
						suppressPlayInteraction = false;
					}
					return false;
				}
			}
			if (playerComponent) {
				await playerComponent.play();
			} else {
				await videoElement.play();
			}
			clearPendingVideoRetry();
			return true;
		} catch {
			if (suppressInteractionPost) {
				suppressPlayInteraction = false;
			}
			ignorePauseEventUntilMs =
				(typeof performance !== 'undefined' ? performance.now() : Date.now()) + 500;
			if (queueRetryOnFailure) {
				queueVideoRetry();
			}
			return false;
		}
	}

	async function acquireControllerSession(): Promise<LessonSession | null> {
		if (acquireControllerSessionInFlight) {
			return await acquireControllerSessionInFlight;
		}

		const acquireGeneration = controllerAcquireGeneration;
		const acquirePromise = (async () => {
			controllerAcquireInFlight = true;
			try {
				const expanded = await acquireLessonControl();
				if (acquireGeneration !== controllerAcquireGeneration) {
					return null;
				}
				if (expanded.error) {
					failClosedControl(expanded.error.detail, {
						action: actionForErrorResponse(expanded.$status, expanded.error.detail)
					});
					return null;
				}

				if (controllerSessionId !== expanded.data.controller_session_id) {
					// Old seeks cannot decrement the counter after control is replaced.
					// Start the new controller with no pending seeks of its own.
					seekInteractionsInFlight = 0;
				}
				controllerSessionId = expanded.data.controller_session_id;
				const session = responseSession(expanded);
				if (!session) return null;
				applySession(session);
				return session;
			} catch (error) {
				if (acquireGeneration !== controllerAcquireGeneration) {
					return null;
				}
				failClosedControl(error instanceof Error ? error.message : String(error));
				return null;
			}
		})();
		acquireControllerSessionInFlight = acquirePromise;
		try {
			return await acquirePromise;
		} finally {
			if (acquireControllerSessionInFlight === acquirePromise) {
				acquireControllerSessionInFlight = null;
				controllerAcquireInFlight = false;
			}
		}
	}

	async function ensureControllerSession(): Promise<boolean> {
		if (controllerSessionId) {
			return true;
		}

		return (await acquireControllerSession()) != null;
	}

	function hasExpiredControllerLease(): boolean {
		return (
			controllerSessionId != null &&
			controllerLeaseObservedAtMs != null &&
			controllerLeaseDurationMs != null &&
			Date.now() >=
				controllerLeaseObservedAtMs + controllerLeaseDurationMs - CONTROL_RECOVERY_GRACE_MS
		);
	}

	async function recoverExpiredControl({ force = false }: { force?: boolean } = {}) {
		if (
			!browser ||
			!canParticipate ||
			sessionCleanupInFlight ||
			expiredControlRecoveryInFlight ||
			(!force && !hasExpiredControllerLease()) ||
			!controllerSessionId
		) {
			return;
		}

		expiredControlRecoveryInFlight = true;
		const shouldResumePlayback =
			playbackInteractionAllowed && !paused && !playbackLocked && !isVideoAtEnd();
		controllerSessionId = null;
		clearControllerLease();
		latestPlaybackInteraction = null;
		playbackSessionRefreshController?.abort();
		playbackSessionRefreshController = null;

		try {
			const session = await acquireControllerSession();
			if (!session) {
				return;
			}

			if (session.last_known_offset_ms != null && session.last_known_offset_ms > 0) {
				resumeOffsetOnCanPlay = session.last_known_offset_ms;
				applyPendingResumeOffset();
			}
			if (
				shouldResumePlayback &&
				allowsPlaybackInteraction(session.state) &&
				!playbackLocked &&
				!isVideoAtEnd()
			) {
				queueVideoRetry();
			}
		} finally {
			expiredControlRecoveryInFlight = false;
		}
	}

	async function cleanupLectureVideoSession({
		postPause,
		releaseControl
	}: {
		postPause: boolean;
		releaseControl: boolean;
	}) {
		cancelChatPause?.();
		cancelAudioStartHold?.();
		if (sessionCleanupInFlight) return;

		const cleanupSessionId = controllerSessionId;
		if (!cleanupSessionId) return;

		sessionCleanupInFlight = true;

		if (leaseInterval) {
			clearInterval(leaseInterval);
			leaseInterval = null;
		}

		cancelPendingNarration();
		clearPendingVideoRetry();

		if (videoElement && !videoElement.paused) {
			suppressPauseInteraction = true;
			videoElement.pause();
		}

		const shouldPostPause =
			postPause && playbackInteractionAllowed && !playbackLocked && !isVideoAtEnd();

		try {
			if (shouldPostPause) {
				const expanded = await postLessonInteraction({
					type: 'video_paused',
					controller_session_id: cleanupSessionId,
					expected_state_version: stateVersion,
					idempotency_key: crypto.randomUUID(),
					offset_ms: Math.round(currentTimeMs)
				});
				if (!expanded.error) {
					applyResponseSession(expanded);
				}
			}
		} catch {
			// Best-effort cleanup during navigation/unload.
		}

		try {
			if (releaseControl) {
				await releaseLessonControl(cleanupSessionId);
			}
		} catch {
			// Best-effort cleanup during navigation/unload.
		} finally {
			if (controllerSessionId === cleanupSessionId) {
				controllerSessionId = null;
				clearControllerLease();
			}
			sessionCleanupInFlight = false;
		}
	}

	async function loadLessonLanguages() {
		const expanded = api.expandResponse(
			await api.getLectureSlideThreadLanguages(fetch, classId, threadId)
		);
		if (expanded.error) return;
		lessonLanguages = expanded.data.languages;
		lessonLanguageCode = expanded.data.current_language_code;
	}

	async function changeLanguage(languageCode: string) {
		const sessionId = controllerSessionId;
		if (!sessionId || languageChangeInFlight || languageCode === lessonLanguageCode) return;
		languageChangeInFlight = true;
		cancelPendingNarration();
		if (videoElement && !videoElement.paused) {
			suppressPauseInteraction = true;
			videoElement.pause();
		}
		const failureMessage =
			'We could not change the lesson language. Refresh the lesson to continue.';
		try {
			if (playbackInteractionAllowed && !playbackLocked && !isVideoAtEnd()) {
				const paused = await postLessonInteraction({
					type: 'video_paused',
					controller_session_id: sessionId,
					expected_state_version: stateVersion,
					idempotency_key: crypto.randomUUID(),
					offset_ms: Math.round(currentTimeMs)
				});
				if (failClosedOnConflict(paused)) return;
				if (paused.error) {
					failClosedControl(paused.error.detail || failureMessage);
					return;
				}
			}
			const expanded = await postLessonInteraction({
				type: 'language_changed',
				controller_session_id: sessionId,
				expected_state_version: stateVersion,
				idempotency_key: crypto.randomUUID(),
				language_code: languageCode
			});
			if (failClosedOnConflict(expanded)) return;
			if (expanded.error) {
				failClosedControl(expanded.error.detail || failureMessage, {
					action: actionForErrorResponse(expanded.$status, expanded.error.detail)
				});
				return;
			}
			await cleanupLectureVideoSession({ postPause: false, releaseControl: true });
			dispatch('languagechange');
		} catch (error) {
			failClosedControl(error instanceof Error ? error.message : failureMessage);
		} finally {
			languageChangeInFlight = false;
		}
	}

	async function initSession() {
		resetState();

		const interactions = await reconstructFromHistory();
		historyInteractions = interactions;
		historyLoaded = true;
		if (!canParticipate) {
			if (initialSession) {
				applySession(initialSession);
				initialStartOffsetMs = initialSession.last_known_offset_ms ?? 0;
				if (sessionState === 'awaiting_answer' && currentQuestion) {
					questionPresentedForId = currentQuestion.id;
				}
			}
			return;
		}

		// If resuming mid-session, seek video to last known offset
		const session = await acquireControllerSession();
		if (!session) {
			return;
		}
		initialStartOffsetMs = session.last_known_offset_ms ?? 0;
		if (session.last_known_offset_ms && session.last_known_offset_ms > 0) {
			resumeOffsetOnCanPlay = session.last_known_offset_ms;
		}

		// If resuming mid-question, replay the intro narration
		if (sessionState === 'awaiting_answer' && currentQuestion) {
			questionPresentedForId = currentQuestion.id;
			if (currentQuestion.intro_text) {
				subtitleText = currentQuestion.intro_text;
			}
			if (currentQuestion.intro_narration_id) {
				playerDisabled = true;
				introNarrationPending = true;
				void playNarration(currentQuestion.intro_narration_id, () => {
					playerDisabled = false;
					introNarrationPending = false;
					subtitleText = null;
				});
			} else {
				subtitleText = null;
			}
		}

		if (
			sessionState === 'awaiting_post_answer_resume' &&
			currentContinuation?.post_answer_narration_id
		) {
			beginPostAnswerNarration(currentContinuation.post_answer_narration_id);
		} else if (
			sessionState === 'awaiting_post_answer_resume' &&
			!hasVisiblePostAnswerFeedback(currentContinuation)
		) {
			maybeAutoContinueAfterPostAnswer();
		}

		applyPendingResumeOffset();
		if (playbackInteractionAllowed && !playbackLocked && !isVideoAtEnd()) {
			queueVideoRetry();
		}

		// Start lease renewal every 20 seconds
		leaseNetworkFailures = 0;
		leaseInterval = setInterval(async () => {
			if (!controllerSessionId) return;
			try {
				const renewingControllerSessionId = controllerSessionId;
				const expanded = await renewLessonControl(renewingControllerSessionId);
				leaseNetworkFailures = 0;
				if (expanded.error) {
					if (isControllerLeaseExpiredError(expanded)) {
						await recoverExpiredControl({ force: true });
						return;
					}
					failClosedControl(expanded.error.detail, {
						action: actionForErrorResponse(expanded.$status, expanded.error.detail)
					});
					return;
				}
				if (controllerSessionId !== renewingControllerSessionId) {
					return;
				}
				setControllerLease(expanded.data.lease_duration_ms);
			} catch (error) {
				if (error instanceof TypeError && ++leaseNetworkFailures < 3) return;
				failClosedControl(error instanceof Error ? error.message : String(error), {
					action: error instanceof TypeError ? 'refresh' : null
				});
			}
		}, 20_000);
	}

	async function reconstructFromHistory(
		prefetchedInteractions: LessonInteractionHistoryItem[] | null = null
	): Promise<LessonInteractionHistoryItem[]> {
		let interactions = prefetchedInteractions;
		if (interactions == null) {
			const historyResponse = await api.getLessonHistory(fetch, classId, threadId);
			const historyExpanded = api.expandResponse(historyResponse);
			if (historyExpanded.error) {
				setInitError(
					historyExpanded.error.detail ||
						'We could not load your lesson progress. Refresh the lesson and try again.',
					actionForErrorResponse(historyExpanded.$status, historyExpanded.error.detail)
				);
				return [];
			}
			interactions = historyExpanded.data.interactions;
		}

		// Track question_id → question metadata needed to rebuild the sidebar state from history.
		const questionInfo = new SvelteMap<
			number,
			{
				questionText: string;
				stopOffsetMs: number;
				options: {
					id: number;
					option_text: string;
					post_answer_text?: string | null;
				}[];
				correctOptionId: number | null;
			}
		>();

		const answerInfo = new SvelteMap<
			number,
			{
				optionId: number;
				optionText: string;
				postAnswerText: string | null;
			}
		>();

		for (const item of interactions) {
			if (item.question_id != null) {
				const existingQuestion = questionInfo.get(item.question_id);
				questionInfo.set(item.question_id, {
					questionText: item.question_text ?? existingQuestion?.questionText ?? '',
					stopOffsetMs:
						item.event_type === 'question_presented'
							? (item.offset_ms ?? existingQuestion?.stopOffsetMs ?? 0)
							: (existingQuestion?.stopOffsetMs ?? 0),

					options:
						item.question_options && item.question_options.length > 0
							? mergeQuestionOptions(existingQuestion?.options ?? [], item.question_options)
							: (existingQuestion?.options ?? []),
					correctOptionId: item.correct_option_id ?? existingQuestion?.correctOptionId ?? null
				});
			}
			if (
				item.event_type === 'answer_submitted' &&
				item.question_id != null &&
				item.check_outcome
			) {
				checkOutcomes.set(item.question_id, item.check_outcome);
			}
			if (
				item.event_type === 'answer_submitted' &&
				item.question_id != null &&
				item.option_id != null
			) {
				const postAnswerText =
					item.question_options?.find((option) => option.id === item.option_id)?.post_answer_text ??
					questionInfo.get(item.question_id)?.options.find((option) => option.id === item.option_id)
						?.post_answer_text ??
					null;
				answerInfo.set(item.question_id, {
					optionId: item.option_id,
					optionText: item.option_text ?? '',
					postAnswerText
				});
			}
		}

		// Build allQuestions from presented questions (in order)
		let position = 1;
		for (const [qId, info] of questionInfo) {
			if (!allQuestions.find((q) => q.id === qId)) {
				allQuestions = [
					...allQuestions,
					{
						id: qId,
						position,
						questionText: info.questionText,
						stopOffsetMs: info.stopOffsetMs
					}
				];
			}
			position++;
		}

		// Build answeredQuestions from answers
		for (const [qId, answer] of answerInfo) {
			if (!answeredQuestions.has(qId)) {
				const question = questionInfo.get(qId);
				answeredQuestions.set(qId, {
					selectedOptionId: answer.optionId,
					correctOptionId: question?.correctOptionId ?? null,
					options: question?.options.length
						? question.options
						: [
								{
									id: answer.optionId,
									option_text: answer.optionText,
									post_answer_text: answer.postAnswerText
								}
							],
					postAnswerText: answer.postAnswerText
				});
			}
		}

		return interactions;
	}

	function applySession(session: LessonSession) {
		sessionState = session.state;
		stateVersion = session.state_version;
		if (session.check_outcome && session.current_question?.type === 'open_ended')
			checkOutcomes.set(session.current_question.id, session.check_outcome);
		currentQuestion = session.current_question;
		if (currentQuestion?.type === 'open_ended' && session.state === 'awaiting_answer') {
			panelPosition = 'split';
			activeMobilePanel = 'chat';
		}
		currentContinuation = session.current_continuation;
		sessionQuestionMarkers = session.question_markers ?? [];
		if (session.controller.has_control) {
			setControllerLease(session.controller.lease_duration_ms);
		} else {
			clearControllerLease();
		}
		if (session.state !== 'awaiting_post_answer_resume') {
			autoContinueFailed = false;
		}
		furthestOffsetMs = session.furthest_offset_ms ?? 0;
		timelineBypassEnabled = session.timeline_bypass_enabled;
		playbackRateMin = session.playback_rate_min;
		playbackRateMax = session.playback_rate_max;
		playbackRateStep = session.playback_rate_step;
		questionPlaybackLocked =
			session.state === 'awaiting_answer' || session.state === 'awaiting_post_answer_resume';
		if (
			session.state === 'playing' &&
			session.current_question &&
			currentTimeMs < session.current_question.stop_offset_ms
		) {
			questionPresentedForId = null;
		}

		trackQuestion(session.current_question);
		trackQuestion(session.current_continuation?.next_question ?? null);
		dispatch('sessionchange', session);
	}

	export async function refreshCheckSession() {
		if (controllerSessionId) await refreshLectureVideoSession(controllerSessionId);
	}

	export async function skipCheck(): Promise<boolean> {
		if (!controllerSessionId || !currentQuestion || sessionState !== 'awaiting_answer')
			return false;
		if (!currentQuestion.allow_skip && !timelineBypassEnabled) return false;
		answerSubmissionInFlight = true;
		try {
			const expanded = await postLessonInteraction({
				type: 'answer_submitted',
				controller_session_id: controllerSessionId,
				expected_state_version: stateVersion,
				idempotency_key: crypto.randomUUID(),
				question_id: currentQuestion.id,
				skip: true
			});
			if (failClosedOnConflict(expanded)) return false;
			if (expanded.error) {
				failClosedControl(
					expanded.error.detail || 'We could not skip this check. Refresh the lesson to continue.',
					{ action: actionForErrorResponse(expanded.$status, expanded.error.detail) }
				);
				return false;
			}
			return !!applyResponseSession(
				expanded,
				'We could not skip this check. Refresh the lesson to continue.'
			);
		} catch (error) {
			failClosedControl(error instanceof Error ? error.message : String(error));
			return false;
		} finally {
			answerSubmissionInFlight = false;
		}
	}

	let cancelChatPause: (() => void) | null = null;
	let chatPauseOffsetMs: number | null = null;

	export async function pauseForChatSubmit() {
		cancelChatPause?.();
		abortNarrationPlaybackForChatSubmit();
		if (!canParticipate || playbackLocked || !playbackInteractionAllowed) return;
		if (paused || videoElement?.paused) return;

		const candidates = [
			playerComponent?.getChatBreakOffset(currentTimeMs),
			lectureChatBreakOffset(
				currentTimeMs,
				[],
				audioSegments.map((segment) => segment.endOffsetMs)
			)
		].filter((offset): offset is number => offset != null);
		const offset = candidates.length ? Math.min(...candidates) : null;
		if (offset != null) {
			chatPauseOffsetMs = offset;
			const cancelled = await new Promise<boolean>((resolve) => {
				const started = Date.now();
				const finish = (cancelled: boolean) => {
					clearInterval(timer);
					cancelChatPause = null;
					chatPauseOffsetMs = null;
					resolve(cancelled);
				};
				const timer = setInterval(() => {
					if (
						paused ||
						videoElement?.paused ||
						(usesAudioSegmentBoundaries
							? currentTimeMs
							: (videoElement?.currentTime ?? 0) * 1000) >= offset ||
						Date.now() - started >= 30_000
					) {
						finish(false);
					}
				}, 25);
				cancelChatPause = () => finish(true);
			});
			if (cancelled) return;
		}
		videoElement?.pause();
		await ensureControllerSession();
	}

	export function getPlaybackPositionMs(): number {
		return Math.round(currentTimeMs);
	}

	export async function continueWatchingAfterChat(): Promise<boolean> {
		if (!canParticipate) {
			return false;
		}

		// Continuing supersedes a chat pause that may still be waiting for a break.
		cancelChatPause?.();

		if (sessionState === 'awaiting_post_answer_resume') {
			return requestContinue();
		}

		if (playbackLocked || !playbackInteractionAllowed) {
			return false;
		}

		if (videoElement && !videoElement.paused) {
			return true;
		}

		if (!(await ensureControllerSession())) {
			return false;
		}

		return tryPlayVideo({
			suppressInteractionPost: true,
			queueRetryOnFailure: true
		});
	}

	// =========================================================================
	// Video event handlers
	// =========================================================================

	function applyPendingResumeOffset() {
		if (resumeOffsetOnCanPlay == null || !videoElement) return;
		if (videoElement.readyState < HTMLMediaElement.HAVE_METADATA) return;

		setVideoPosition(resumeOffsetOnCanPlay);
		resumeOffsetOnCanPlay = null;
	}

	function setVideoPosition(offsetMs: number) {
		if (!videoElement) return;
		currentTimeMs = offsetMs;
		playerComponent?.setPlaybackPosition(offsetMs);
	}

	function clearQuestionBoundaryTimer() {
		if (questionBoundaryTimer == null) return;
		clearTimeout(questionBoundaryTimer);
		questionBoundaryTimer = null;
	}

	function stopQuestionReviewAtBoundary() {
		if (!currentQuestion || !videoElement || !questionReviewPlaybackAllowed) return;

		clearQuestionBoundaryTimer();
		if (!videoElement.paused) {
			questionPresentationVersion += 1;
			suppressPauseInteraction = true;
			videoElement.pause();
		}
		setVideoPosition(currentQuestion.stop_offset_ms);
	}

	function reachQuestionBoundary() {
		if (questionReviewPlaybackAllowed) {
			stopQuestionReviewAtBoundary();
			return;
		}
		presentCurrentQuestion();
	}

	function presentCurrentQuestion(shouldResumePlaybackOverride?: boolean) {
		const question = currentQuestion;
		if (
			!question ||
			!videoElement ||
			sessionState !== 'playing' ||
			playerDisabled ||
			seekInteractionsInFlight > 0 ||
			answeredQuestions.has(question.id) ||
			questionPresentedForId === question.id
		) {
			return;
		}

		const rollbackState: QuestionPresentationRollbackState = {
			questionId: question.id,
			sessionState,
			subtitleText,
			offsetMs: question.stop_offset_ms,
			shouldResumePlayback: shouldResumePlaybackOverride ?? !videoElement.paused
		};

		clearQuestionBoundaryTimer();
		questionPlaybackLocked = true;
		questionPresentationVersion += 1;
		if (!videoElement.paused) {
			suppressPauseInteraction = true;
			videoElement.pause();
		}
		setVideoPosition(question.stop_offset_ms);
		questionPresentedForId = question.id;
		void beginIntroFlow(rollbackState);
	}

	function scheduleQuestionBoundary() {
		clearQuestionBoundaryTimer();
		if (usesAudioSegmentBoundaries) return;
		const question = currentQuestion;
		const presentingQuestion = sessionState === 'playing' && !questionPlaybackLocked;

		if (
			!question ||
			!videoElement ||
			paused ||
			videoElement.paused ||
			(!presentingQuestion && !questionReviewPlaybackAllowed) ||
			playerDisabled ||
			seekInteractionsInFlight > 0 ||
			(presentingQuestion && answeredQuestions.has(question.id)) ||
			(presentingQuestion && questionPresentedForId === question.id)
		) {
			return;
		}

		const remainingMediaMs = question.stop_offset_ms - currentTimeMs;
		if (remainingMediaMs <= 0) {
			reachQuestionBoundary();
			return;
		}

		// `timeupdate` may arrive hundreds of milliseconds after the playhead crosses
		// a checkpoint, so schedule against media time and retain `handleTimeUpdate`
		// only as the fallback for delayed or throttled timers.
		const rate = playbackRate > 0 ? playbackRate : 1;
		const minimumDelayMs =
			videoElement.readyState < HTMLMediaElement.HAVE_FUTURE_DATA
				? QUESTION_BOUNDARY_STALL_RETRY_MS
				: 0;
		questionBoundaryTimer = setTimeout(
			() => {
				questionBoundaryTimer = null;
				const activeQuestion = currentQuestion;
				if (!activeQuestion || !videoElement) return;

				const remainingMs = activeQuestion.stop_offset_ms - currentTimeMs;
				if (remainingMs > 0) {
					scheduleQuestionBoundary();
					return;
				}
				reachQuestionBoundary();
			},
			Math.max(minimumDelayMs, remainingMediaMs / rate)
		);
	}

	async function rollbackQuestionPresentedFailure(
		rollbackState: QuestionPresentationRollbackState
	) {
		if (questionPresentedForId !== rollbackState.questionId) {
			return;
		}

		questionPresentedForId = null;
		questionPlaybackLocked = false;
		suppressPauseInteraction = false;
		playerDisabled = false;
		introNarrationPending = false;
		sessionState = rollbackState.sessionState;
		subtitleText = rollbackState.subtitleText;

		if (!videoElement) {
			return;
		}

		setVideoPosition(rollbackState.offsetMs);
		if (rollbackState.shouldResumePlayback) {
			await tryPlayVideo({
				suppressInteractionPost: true,
				queueRetryOnFailure: true
			});
		}
	}

	function handleCanPlay() {
		applyPendingResumeOffset();
		videoReadyForPlayback = true;
		scheduleQuestionBoundary();
	}

	function handleTimeUpdate() {
		if (usesAudioSegmentBoundaries) return;
		// The playhead already moved but currentQuestion still reflects the
		// pre-seek session; acting now would auto-present the wrong question.
		if (seekInteractionsInFlight > 0) return;
		if (questionReviewPlaybackAllowed && currentQuestion) {
			if (currentTimeMs >= currentQuestion.stop_offset_ms) {
				stopQuestionReviewAtBoundary();
			}
			return;
		}

		if (sessionState !== 'playing' || !currentQuestion || playerDisabled) return;
		if (answeredQuestions.has(currentQuestion.id)) return;

		if (currentTimeMs >= currentQuestion.stop_offset_ms) {
			presentCurrentQuestion();
		}
	}

	function handleAudioSegmentEnded(offsetMs: number): boolean {
		currentTimeMs = offsetMs;
		const question = currentQuestion;
		if (questionReviewPlaybackAllowed) {
			if (question?.stop_offset_ms === offsetMs) {
				stopQuestionReviewAtBoundary();
				return true;
			}
			return false;
		}
		if (
			question != null &&
			sessionState === 'playing' &&
			!playerDisabled &&
			!answeredQuestions.has(question.id) &&
			question.stop_offset_ms === offsetMs
		) {
			presentCurrentQuestion(true);
			return true;
		}
		if (chatPauseOffsetMs != null && offsetMs >= chatPauseOffsetMs) {
			videoElement?.pause();
			return true;
		}
		return false;
	}

	function handlePause() {
		const nowMs = typeof performance !== 'undefined' ? performance.now() : Date.now();
		if (ignorePauseEventUntilMs > nowMs) {
			ignorePauseEventUntilMs = 0;
			return;
		}
		ignorePauseEventUntilMs = 0;
		if (suppressPauseInteraction) {
			suppressPauseInteraction = false;
			return;
		}
		if (isVideoAtEnd()) {
			return;
		}
		if (playbackLocked) return;
		if (!controllerSessionId || !playbackInteractionAllowed) return;
		queuePlaybackInteraction('video_paused');
	}

	function handlePlay() {
		clearPendingVideoRetry();
		if (!videoElement) return;
		if (questionReviewPlaybackAllowed) {
			if (currentQuestion && currentTimeMs >= currentQuestion.stop_offset_ms) {
				stopQuestionReviewAtBoundary();
			}
			return;
		}
		if (playbackLocked) {
			suppressPauseInteraction = true;
			videoElement.pause();
			return;
		}
		if (suppressPlayInteraction) {
			suppressPlayInteraction = false;
			return;
		}
		dispatch('playbackresumed');
		if (!controllerSessionId || !playbackInteractionAllowed) return;
		queuePlaybackInteraction('video_resumed');
	}

	async function handleSeek(toOffsetMs: number, fromOffsetMs: number) {
		const seekControllerSessionId = controllerSessionId;

		if (!seekControllerSessionId || !videoElement || (playbackLocked && !timelineBypassEnabled))
			return;
		if (toOffsetMs === fromOffsetMs) return;

		const payload = {
			type: 'video_seeked' as const,
			controller_session_id: seekControllerSessionId,
			expected_state_version: stateVersion,
			idempotency_key: crypto.randomUUID(),
			from_offset_ms: fromOffsetMs,
			to_offset_ms: toOffsetMs
		};

		if (currentQuestion && !answeredQuestions.has(currentQuestion.id)) {
			questionPresentedForId =
				toOffsetMs < currentQuestion.stop_offset_ms ? null : questionPresentedForId;
		}

		const wasInQuestionState = hasVisibleQuestionPrompt(sessionState);
		seekInteractionsInFlight += 1;
		try {
			const expanded = await postLessonInteraction(payload);
			if (controllerSessionId !== seekControllerSessionId) {
				return;
			}
			if (failClosedOnConflict(expanded)) {
				return;
			}
			if (!expanded.error) {
				if (
					!applyResponseSession(
						expanded,
						'We could not save your new video spot. Refresh the lesson to continue.'
					)
				) {
					setVideoPosition(fromOffsetMs);
					return;
				}
				if (wasInQuestionState && sessionState === 'playing') {
					cancelPendingNarration();
					subtitleText = null;
					playerDisabled = false;
					introNarrationPending = false;
					postAnswerNarrationPending = false;
					if (seekInteractionsInFlight === 1) {
						setVideoPosition(toOffsetMs);
					}
				}
				return;
			}

			setVideoPosition(fromOffsetMs);
			failClosedControl(
				expanded.error.detail ||
					'We could not save your new video spot. Refresh the lesson to continue.',
				{
					action: actionForErrorResponse(expanded.$status, expanded.error.detail)
				}
			);
		} catch (error) {
			if (controllerSessionId !== seekControllerSessionId) {
				return;
			}
			setVideoPosition(fromOffsetMs);
			failClosedControl(error instanceof Error ? error.message : String(error));
		} finally {
			if (controllerSessionId === seekControllerSessionId) {
				seekInteractionsInFlight = Math.max(0, seekInteractionsInFlight - 1);
			}
		}
	}

	async function handleVideoEnded() {
		const endedControllerSessionId = controllerSessionId;
		if (!endedControllerSessionId) return;
		try {
			const expanded = await postLessonInteraction({
				type: 'video_ended',
				controller_session_id: endedControllerSessionId,
				expected_state_version: stateVersion,
				idempotency_key: crypto.randomUUID(),
				offset_ms: Math.round(currentTimeMs)
			});
			if (controllerSessionId !== endedControllerSessionId) {
				return;
			}
			if (failClosedOnConflict(expanded)) {
				return;
			}
			if (!expanded.error) {
				applyResponseSession(
					expanded,
					'We could not mark this lesson complete. Refresh the lesson and try again.'
				);
				return;
			}

			failClosedControl(
				expanded.error.detail ||
					'We could not mark this lesson complete. Refresh the lesson and try again.',
				{
					action: actionForErrorResponse(expanded.$status, expanded.error.detail)
				}
			);
		} catch (error) {
			if (controllerSessionId !== endedControllerSessionId) {
				return;
			}
			failClosedControl(error instanceof Error ? error.message : String(error));
		}
	}

	// =========================================================================
	// Intro / narration flow
	// =========================================================================

	async function getNarrationAudioSrc(narrationId: number): Promise<string> {
		const cached = narrationAudioSrcById.get(narrationId);
		if (cached) return cached;

		const narrationSrcPromise = (async () => {
			try {
				const narrationUrl =
					lessonMode === 'lecture_slides'
						? api.lectureSlideNarrationUrl(classId, threadId, narrationId)
						: api.lectureVideoNarrationUrl(classId, threadId, narrationId);
				const response = await fetch(narrationUrl);
				if (!response.ok) {
					throw new Error(`Failed to load narration ${narrationId}`);
				}
				const blob = await response.blob();
				const objectUrl = URL.createObjectURL(blob);
				narrationObjectUrls.add(objectUrl);
				resolvedNarrationAudioSrcById.set(narrationId, objectUrl);
				return objectUrl;
			} catch (error) {
				narrationAudioSrcById.delete(narrationId);
				resolvedNarrationAudioSrcById.delete(narrationId);
				throw error;
			}
		})();

		narrationAudioSrcById.set(narrationId, narrationSrcPromise);
		return narrationSrcPromise;
	}

	async function playNarration(
		narrationId: number,
		onComplete: () => void,
		onChatAbort: () => void = onComplete
	) {
		stopNarrationPlayback();
		dispatch('narrationplaybackstarted');
		const playbackGeneration = narrationPlaybackGeneration;
		pendingNarrationCompletion = onComplete;
		pendingNarrationChatAbort = onChatAbort;

		try {
			const narrationSrc = await getNarrationAudioSrc(narrationId);
			if (playbackGeneration !== narrationPlaybackGeneration) {
				return;
			}
			const audio = new Audio(narrationSrc);
			audio.volume = narrationVolume;
			audio.playbackRate = playbackRate;
			currentNarrationAudio = audio;
			audio.addEventListener('ended', () => {
				if (playbackGeneration !== narrationPlaybackGeneration) {
					return;
				}
				if (manualPlaybackTarget === 'narration' && currentNarrationAudio === audio) {
					clearPendingVideoRetry();
				}
				if (currentNarrationAudio === audio) {
					currentNarrationAudio = null;
				}
				completePendingNarration();
			});
			audio.addEventListener('error', () => {
				if (playbackGeneration !== narrationPlaybackGeneration) {
					return;
				}
				if (manualPlaybackTarget === 'narration' && currentNarrationAudio === audio) {
					clearPendingVideoRetry();
				}
				if (currentNarrationAudio === audio) {
					currentNarrationAudio = null;
				}
				completePendingNarration();
			});
			try {
				await audio.play();
				if (playbackGeneration !== narrationPlaybackGeneration) {
					audio.pause();
					return;
				}
				clearPendingVideoRetry();
			} catch {
				if (playbackGeneration !== narrationPlaybackGeneration) {
					return;
				}
				pendingNarrationCleanup = () => {
					audio.pause();
					if (currentNarrationAudio === audio) {
						currentNarrationAudio = null;
					}
				};
				queueNarrationRetry();
			}
		} catch {
			if (playbackGeneration !== narrationPlaybackGeneration) {
				return;
			}
			currentNarrationAudio = null;
			completePendingNarration();
		}
	}

	async function beginIntroFlow(rollbackState?: QuestionPresentationRollbackState) {
		if (!currentQuestion) return;

		// Show intro text as subtitle
		if (currentQuestion.intro_text) {
			subtitleText = currentQuestion.intro_text;
		}

		// Play intro narration if available
		if (currentQuestion.type === 'open_ended') {
			const question = currentQuestion;
			playerDisabled = true;
			introNarrationPending = true;
			void postQuestionPresented(rollbackState).then(() => {
				if (sessionState !== 'awaiting_answer') return;
				if (question.intro_narration_id) {
					void playNarration(question.intro_narration_id, () => {
						playerDisabled = false;
						introNarrationPending = false;
						subtitleText = null;
					});
				} else {
					playerDisabled = false;
					introNarrationPending = false;
					subtitleText = null;
				}
			});
			return;
		}
		if (currentQuestion.intro_narration_id) {
			playerDisabled = true;
			introNarrationPending = true;
			void playNarration(currentQuestion.intro_narration_id, () => {
				playerDisabled = false;
				introNarrationPending = false;
				subtitleText = null;
				void postQuestionPresented(rollbackState);
			});
		} else {
			void postQuestionPresented(rollbackState);
		}
	}

	// =========================================================================
	// Interaction posts
	// =========================================================================

	async function postQuestionPresented(rollbackState?: QuestionPresentationRollbackState) {
		if (!controllerSessionId || !currentQuestion) return;
		try {
			const expanded = await postLessonInteraction({
				type: 'question_presented',
				controller_session_id: controllerSessionId,
				expected_state_version: stateVersion,
				idempotency_key: crypto.randomUUID(),
				question_id: currentQuestion.id,
				offset_ms: currentQuestion.stop_offset_ms
			});
			if (failClosedOnConflict(expanded)) {
				return;
			}
			if (!expanded.error) {
				applyResponseSession(expanded);
				if (!introNarrationPending) subtitleText = null;
				return;
			}
		} catch {
			// Roll back optimistic question-presentation UI on non-conflict failures.
		}

		if (rollbackState) {
			await rollbackQuestionPresentedFailure(rollbackState);
		}
	}

	async function handleSkipQuestion() {
		if (
			!canParticipate ||
			!controllerSessionId ||
			!timelineBypassEnabled ||
			!currentQuestion ||
			sessionState !== 'awaiting_answer' ||
			introNarrationPending ||
			answerSubmissionInFlight ||
			seekInteractionsInFlight > 0
		) {
			return;
		}

		await handleSeek(currentQuestion.stop_offset_ms + 1, currentTimeMs);
		if (controllerSessionId && playbackInteractionAllowed && !playbackLocked) {
			await tryPlayVideo({ queueRetryOnFailure: true });
		}
	}

	async function handleSelectOption(optionId: number) {
		if (
			!controllerSessionId ||
			!currentQuestion ||
			introNarrationPending ||
			answerSubmissionInFlight
		) {
			return;
		}
		const questionAtAnswer = currentQuestion;
		autoContinueFailed = false;
		answerSubmissionInFlight = true;
		pauseVideoForAnswerSubmission();

		try {
			const expanded = await postLessonInteraction({
				type: 'answer_submitted',
				controller_session_id: controllerSessionId,
				expected_state_version: stateVersion,
				idempotency_key: crypto.randomUUID(),
				question_id: currentQuestion.id,
				option_id: optionId
			});
			if (failClosedOnConflict(expanded)) {
				return;
			}
			if (expanded.error) {
				failClosedControl(
					expanded.error.detail ||
						'We could not submit your answer. Refresh the lesson to continue.',
					{
						action: actionForErrorResponse(expanded.$status, expanded.error.detail)
					}
				);
				return;
			}

			const session = responseSession(expanded);
			if (!session) {
				failClosedControl('We could not submit your answer. Refresh the lesson to continue.');
				return;
			}
			const continuationAtAnswer = session.current_continuation;
			appendAnswerToHistory(
				questionAtAnswer,
				optionId,
				continuationAtAnswer?.correct_option_id ?? null,
				continuationAtAnswer?.post_answer_text ?? null
			);
			applySession(session);

			// Record answer immediately so the marker updates
			if (continuationAtAnswer) {
				answeredQuestions.set(questionAtAnswer.id, {
					selectedOptionId: continuationAtAnswer.option_id ?? optionId,
					correctOptionId: continuationAtAnswer.correct_option_id,
					options: questionAtAnswer.options,
					postAnswerText: continuationAtAnswer.post_answer_text
				});
			}

			subtitleText = null;

			// Play post-answer narration if available
			if (continuationAtAnswer?.post_answer_narration_id) {
				beginPostAnswerNarration(continuationAtAnswer.post_answer_narration_id);
			} else if (!hasVisiblePostAnswerFeedback(currentContinuation)) {
				maybeAutoContinueAfterPostAnswer();
			}
		} catch (error) {
			failClosedControl(error instanceof Error ? error.message : String(error));
		} finally {
			answerSubmissionInFlight = false;
		}
	}

	async function requestContinue(): Promise<boolean> {
		if (autoContinueInFlight) {
			return false;
		}

		autoContinueInFlight = true;
		try {
			const didContinue = await handleContinue();
			autoContinueFailed = !didContinue;
			return didContinue;
		} finally {
			autoContinueInFlight = false;
		}
	}

	async function handleContinue(): Promise<boolean> {
		if (
			!controllerSessionId ||
			!currentContinuation ||
			!currentQuestion ||
			postAnswerNarrationPending
		) {
			return false;
		}

		// Save values before applySession clears them
		const resumeOffsetMs = currentContinuation.resume_offset_ms;
		const lessonDurationMs = durationMsOverride ?? (videoElement?.duration ?? 0) * 1000;
		const completesLesson =
			currentContinuation.next_question == null &&
			Number.isFinite(lessonDurationMs) &&
			lessonDurationMs > 0 &&
			resumeOffsetMs >= lessonDurationMs;
		const previousOffsetMs = currentTimeMs;
		const previousQuestionPlaybackLocked = questionPlaybackLocked;
		let optimisticPlayPromise: Promise<boolean> | null = null;
		const canSeekNow =
			videoElement != null && videoElement.readyState >= HTMLMediaElement.HAVE_METADATA;
		resumeOffsetOnCanPlay = canSeekNow ? null : resumeOffsetMs;
		if (videoElement) {
			questionPlaybackLocked = false;
			if (canSeekNow) {
				setVideoPosition(resumeOffsetMs);
			}
			if (!completesLesson) {
				optimisticPlayPromise = tryPlayVideo({
					suppressInteractionPost: true,
					queueRetryOnFailure: true
				});
			}
		}

		// Ensure answered question is recorded (may already be set from handleSelectOption)
		if (!answeredQuestions.has(currentQuestion.id) && currentContinuation.option_id != null) {
			answeredQuestions.set(currentQuestion.id, {
				selectedOptionId: currentContinuation.option_id,
				correctOptionId: currentContinuation.correct_option_id,
				options: currentQuestion.options,
				postAnswerText: currentContinuation.post_answer_text
			});
		}

		let expanded;
		let optimisticPlayStarted = false;
		try {
			expanded = await postLessonInteraction({
				type: 'video_resumed',
				controller_session_id: controllerSessionId,
				expected_state_version: stateVersion,
				idempotency_key: crypto.randomUUID(),
				offset_ms: resumeOffsetMs
			});
			optimisticPlayStarted = optimisticPlayPromise ? await optimisticPlayPromise : false;
		} catch {
			clearPendingVideoRetry();
			resumeOffsetOnCanPlay = null;
			questionPlaybackLocked = previousQuestionPlaybackLocked;
			if (videoElement) {
				if (!videoElement.paused) {
					suppressPauseInteraction = true;
					videoElement.pause();
				}
				setVideoPosition(previousOffsetMs);
			}
			return false;
		}

		if (failClosedOnConflict(expanded)) {
			resumeOffsetOnCanPlay = null;
			return false;
		}
		if (!expanded.error) {
			if (!applyResponseSession(expanded)) {
				clearPendingVideoRetry();
				resumeOffsetOnCanPlay = null;
				questionPlaybackLocked = previousQuestionPlaybackLocked;
				if (videoElement) {
					if (!videoElement.paused) {
						suppressPauseInteraction = true;
						videoElement.pause();
					}
					setVideoPosition(previousOffsetMs);
				}
				return false;
			}
			questionPresentedForId = null;
			subtitleText = null;

			if (completesLesson) {
				clearPendingVideoRetry();
				currentTimeMs = resumeOffsetMs;
				await handleVideoEnded();
				return isCompletedSession(sessionState);
			}

			// Resume video at the continue offset
			if (videoElement && !optimisticPlayStarted) {
				const canSeekNow = videoElement.readyState >= HTMLMediaElement.HAVE_METADATA;
				resumeOffsetOnCanPlay = canSeekNow ? null : resumeOffsetMs;
				if (canSeekNow) {
					setVideoPosition(resumeOffsetMs);
				}
				void tryPlayVideo({
					suppressInteractionPost: true,
					queueRetryOnFailure: true
				});
			}
			return true;
		}

		clearPendingVideoRetry();
		resumeOffsetOnCanPlay = null;
		questionPlaybackLocked = previousQuestionPlaybackLocked;
		if (videoElement) {
			if (!videoElement.paused) {
				suppressPauseInteraction = true;
				videoElement.pause();
			}
			setVideoPosition(previousOffsetMs);
		}
		return false;
	}

	function isCheckQuestion(questionId: number) {
		return (
			checkOutcomes.has(questionId) ||
			(currentQuestion?.id === questionId && currentQuestion.type === 'open_ended')
		);
	}

	async function scrollToCheckInChat(questionId: number) {
		activeMobilePanel = 'chat';
		await tick();
		dispatch('checkclick', questionId);
	}

	function handleQuestionClick(markerId: number) {
		panelPosition = 'split';
		if (isCheckQuestion(markerId)) {
			void scrollToCheckInChat(markerId);
			return;
		}
		const question: LessonQuestionPrompt | null = currentQuestion;
		if (!answeredQuestions.has(markerId) && !(hasQuestionPrompt && markerId === question?.id))
			return;
		showQuestionGallery = true;
		activeMobilePanel = 'checks';
		scrollToQuestionId = markerId;
	}

	async function handleManualPlaybackRequest() {
		if (manualPlaybackTarget === 'narration' && currentNarrationAudio) {
			try {
				await currentNarrationAudio.play();
				clearPendingVideoRetry();
			} catch {
				queueNarrationRetry();
			}
			return;
		}

		const reacquireControlPromise = controllerSessionId ? null : ensureControllerSession();
		if (reacquireControlPromise && !(await reacquireControlPromise)) {
			return;
		}

		await tryPlayVideo({
			suppressInteractionPost: true,
			queueRetryOnFailure: true
		});
	}

	// =========================================================================
	// Page unload
	// =========================================================================

	function handleBeforeUnload() {
		void cleanupLectureVideoSession({ postPause: true, releaseControl: true });
	}
</script>

{#if !historyLoaded && !initError}
	<div class="h-full w-full bg-white"></div>
{:else if initError}
	<div class="flex h-full w-full items-center justify-center p-4">
		<div
			class="flex w-full max-w-2xl flex-col gap-4 rounded-2xl border border-orange/30 bg-orange-light px-6 py-5 text-slate-900 shadow-sm sm:flex-row sm:items-center sm:justify-between"
		>
			<div class="flex flex-col gap-1">
				<div class="text-base font-semibold text-slate-900">Let's get you back on track</div>
				<div class="text-sm text-slate-700">{initError.detail}</div>
			</div>
			{#if initErrorCanRefresh}
				<button
					type="button"
					class="inline-flex shrink-0 items-center justify-center rounded-full bg-orange px-5 py-2.5 text-sm font-semibold text-white shadow-sm transition hover:bg-orange-dark focus:ring-2 focus:ring-orange focus:ring-offset-2 focus:outline-none"
					onclick={refreshLesson}
				>
					Refresh lesson
				</button>
			{/if}
		</div>
	</div>
{:else}
	<div
		bind:this={lectureContainerElement}
		class="lecture-fullscreen-root h-full w-full overflow-hidden"
	>
		<div
			bind:this={layoutElement}
			bind:clientHeight={layoutHeight}
			bind:clientWidth={layoutWidth}
			class={`lecture-layout mx-auto flex h-full w-full max-w-screen-2xl flex-col gap-6 px-4 py-4 min-[900px]:grid min-[900px]:grid-cols-5 min-[900px]:items-stretch min-[900px]:justify-center min-[900px]:gap-8 min-[900px]:py-6 lg:px-6 oa-mobile:relative oa-mobile:gap-0 oa-mobile:overflow-hidden oa-mobile:p-0 ${sideBySide ? 'oa-mobile:flex-row' : ''} ${groupArchived || lessonUpdated ? 'min-[900px]:grid-rows-[auto_minmax(0,1fr)]' : ''}`}
		>
			{#if groupArchived || lessonUpdated}
				<div
					class="lecture-status-banner flex shrink-0 flex-row items-center justify-between rounded-2xl border border-slate-200 bg-slate-50 p-4 text-slate-800 min-[900px]:col-span-5"
				>
					<div class="flex gap-3">
						<div
							class="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-white text-slate-600"
						>
							{#if lessonUpdated}
								<InfoCircleOutline class="h-5 w-5" />
							{:else}
								<ArchiveOutline class="h-5 w-5" />
							{/if}
						</div>
						<div class="min-w-0">
							<div class="text-sm font-semibold text-slate-900">
								{lessonUpdated ? 'This lesson was updated' : 'Archived lesson'}
							</div>
							<div class="mt-1 text-sm leading-6 text-slate-700">
								{#if lessonUpdated}
									This older lesson session is now view-only. Start a new lesson to continue with
									the latest version.
								{:else}
									This group has been archived, so this lesson is view-only.
								{/if}
							</div>
						</div>
					</div>
					{#if statusAction}
						<div class="shrink-0">
							{@render statusAction()}
						</div>
					{/if}
				</div>
			{/if}
			<div
				bind:this={mediaColumnElement}
				bind:clientHeight={mediaColumnHeight}
				class="lecture-media-col col-span-3 flex min-h-0 min-w-0 flex-1 flex-col min-[900px]:h-full"
				class:resizing-questions={resizingQuestions}
				class:oa-media-settling={sideBySide && sheetSettling}
				style:padding-left={sideBySide ? 'var(--oa-inset-left, 0px)' : undefined}
				style:padding-right={sideBySide && panelClosed ? 'var(--oa-inset-right, 0px)' : undefined}
				inert={compactPlayer && panelPosition === 'expanded' && !sideBySide}
				style:flex={sideBySide
					? `0 0 ${panelClosed ? '100%' : `calc(100% - ${sidePanelWidth})`}`
					: compactPlayer
						? `0 0 min(55%, max(8rem, 100% - 16rem), calc(100vw / ${safePlayerMediaAspectRatio} + ${captionsVisible ? captionHeight : '0px'} + ${showStandaloneContinue ? '3.5rem' : '0px'}))`
						: !isDesktopLayout && showQuestionGallery && activeMobilePanel === 'checks'
							? `0 1 ${100 - questionPanelPercent}%`
							: undefined}
			>
				{#if !canParticipate && showParticipantNotice}
					<div
						class="shrink-0 rounded-2xl border border-slate-200 bg-slate-50 px-4 py-3 text-sm text-slate-700"
					>
						You can view this lecture thread, but playback control and question responses are
						available only to participants.
					</div>
				{/if}
				{#if isCompleted && isDesktopLayout && !canParticipate}
					<LectureVideoCompletedView
						{classId}
						{threadId}
						initialInteractions={historyInteractions}
					/>
				{:else if !isCompleted || canParticipate}
					<div
						class="lecture-video-stage [container-type:size] min-h-0 flex-1"
						class:grid={sideBySide}
						class:items-center={sideBySide}
					>
						{#if lessonUpdated}
							<div
								class="mx-auto flex min-h-0 w-full max-w-[calc(max(var(--lecture-player-min-height),100cqh_-_var(--lecture-player-frame-chrome)_-_var(--lecture-subtitle-height))_*_var(--lecture-media-aspect-ratio)_+_var(--lecture-player-frame-chrome))] shrink-0 items-center justify-center overflow-hidden rounded-3xl border border-slate-200 bg-slate-50 p-6 text-center shadow-sm"
								style={playerFrameStyle}
							>
								<div class="text-sm leading-6 text-slate-600">
									Playback isn't available for this older lesson. Start a new lesson to continue
									with the latest version.
								</div>
							</div>
						{:else}
							<div
								class="mx-auto min-h-0 w-full max-w-[calc(max(var(--lecture-player-min-height),100cqh_-_var(--lecture-player-frame-chrome)_-_var(--lecture-subtitle-height))_*_var(--lecture-media-aspect-ratio)_+_var(--lecture-player-frame-chrome))] shrink-0 overflow-hidden rounded-3xl border border-slate-200 bg-white p-3 shadow-xl oa-mobile:rounded-none oa-mobile:border-0 oa-mobile:p-0 oa-mobile:shadow-none"
								style={playerFrameStyle}
							>
								<LectureVideoPlayer
									bind:this={playerComponent}
									src={lectureVideoSrc}
									{captionsSrc}
									fullscreenTarget={lectureContainerElement}
									hostFullscreen={compactPlayer ? $openAccessFullscreen : null}
									landscape={sideBySide}
									actions={sideBySide && panelClosed ? landscapeActions : undefined}
									actionsPinned={hasQuestionPrompt}
									{mediaKind}
									{audioSegments}
									{durationMsOverride}
									{visualQuestionBoundaryMs}
									{visual}
									bind:mediaAspectRatio={playerMediaAspectRatio}
									displayTitle={sessionState === 'awaiting_answer'
										? 'Answer the learning check to continue'
										: title}
									startOffsetMs={initialStartOffsetMs}
									{questionMarkers}
									subtitleText={sessionState === 'awaiting_post_answer_resume'
										? currentContinuation?.post_answer_text || null
										: captionRepeatsQuestion
											? null
											: subtitleText}
									bind:subtitlesExpanded
									bind:captionsVisible
									subtitlesCollapsed={questionPlaybackLocked &&
										(!introNarrationPending || captionRepeatsQuestion)}
									disabled={playerInteractionDisabled}
									{activeQuestionIds}
									{questionPresentationVersion}
									{furthestOffsetMs}
									allowFullSeek={timelineBypassEnabled ||
										(isCompleted && canParticipate && completedPlaybackReachedEnd)}
									maxSeekOffsetMs={questionReviewSeekLimitMs}
									manualPlaybackPrompt={playbackRequiresManualStart}
									bind:videoElement
									bind:currentTimeMs
									bind:paused
									bind:endedPlayback={videoAtEnd}
									bind:effectiveVolume={playerVolume}
									bind:playbackRate
									{playbackRateMin}
									{playbackRateMax}
									{playbackRateStep}
									ontimeupdate={handleTimeUpdate}
									onseek={handleSeek}
									onended={handleVideoEnded}
									onsegmentended={handleAudioSegmentEnded}
									oncanplay={handleCanPlay}
									onerror={() =>
										failClosedControl(
											'We could not load this video lesson. Refresh the lesson and try again.'
										)}
									onplay={handlePlay}
									onpause={handlePause}
									onquestionclick={handleQuestionClick}
									onmanualplayrequest={handleManualPlaybackRequest}
									languages={lessonLanguages}
									languageCode={lessonLanguageCode}
									onlanguagechange={canParticipate && !languageChangeInFlight
										? changeLanguage
										: undefined}
								/>
							</div>
						{/if}
					</div>
					<div
						class={compactPlayer && !showStandaloneContinue
							? 'hidden'
							: 'flex shrink-0 items-center gap-3 py-2 oa-mobile:justify-center'}
					>
						{#if showStandaloneContinue}
							<button
								type="button"
								class="rounded-lg bg-blue-600 px-6 py-2.5 text-sm font-medium text-white hover:bg-blue-700 disabled:cursor-not-allowed disabled:bg-slate-300"
								disabled={continuePromptProps.continueDisabled}
								onclick={requestContinue}
							>
								Continue
							</button>
						{/if}
						{#if !compactPlayer && showQuestionGallery && (isDesktopLayout || activeMobilePanel === 'checks')}
							<div
								role="slider"
								tabindex="0"
								aria-label="Resize video and questions"
								aria-orientation="vertical"
								aria-valuemin="20"
								aria-valuemax="70"
								aria-valuenow={Math.round(questionPanelPercent)}
								aria-valuetext={`${Math.round(questionPanelPercent)}% questions height`}
								class="group flex h-8 min-w-12 flex-1 cursor-row-resize touch-none items-center justify-center rounded-full focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-slate-400"
								onpointerdown={(event) => {
									if (event.button !== 0) return;
									event.preventDefault();
									event.currentTarget.focus();
									resizeStartY = event.clientY;
									resizeStartPercent = questionPanelPercent;
									resizingQuestions = true;
									event.currentTarget.setPointerCapture(event.pointerId);
								}}
								onpointermove={resizeQuestions}
								onpointerup={(event) => event.currentTarget.releasePointerCapture(event.pointerId)}
								onlostpointercapture={() => (resizingQuestions = false)}
								onkeydown={resizeQuestionsWithKeyboard}
								ondblclick={() => (questionPanelPercent = autoQuestionPanelPercent)}
							>
								<span class="h-px flex-1 bg-slate-200"></span>
								<span
									class="mx-3 h-1 w-10 rounded-full bg-slate-300 transition-colors group-hover:bg-slate-500 group-focus-visible:bg-slate-500"
								></span>
								<span class="h-px flex-1 bg-slate-200"></span>
							</div>
						{/if}
						<button
							type="button"
							class="mx-auto inline-flex shrink-0 items-center justify-center gap-2 self-center rounded-full px-4 py-2 text-sm font-medium text-slate-600 transition-colors hover:bg-slate-100 hover:text-slate-900 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-slate-400 oa-mobile:hidden"
							aria-expanded={showQuestionGallery}
							onclick={() => (showQuestionGallery = !showQuestionGallery)}
						>
							{showQuestionGallery ? 'Hide questions' : 'Show questions'}
							<ChevronDownOutline
								class="size-4 transition-transform duration-250 motion-reduce:transition-none {showQuestionGallery
									? ''
									: 'rotate-180'}"
							/>
						</button>
					</div>
					{#if isDesktopLayout && showQuestionGallery}
						<div
							class="min-h-0 shrink-0 overflow-y-auto"
							style:height={`${questionPanelPercent}%`}
							transition:slide={{ duration: prefersReducedMotion.current ? 0 : 250 }}
						>
							<LectureVideoQuestionGallery
								bind:contentHeight={questionContentHeight}
								{allQuestions}
								currentQuestionId={visibleCurrentQuestion?.id ?? null}
								currentQuestion={visibleCurrentQuestion}
								{currentContinuation}
								{sessionState}
								{answeredQuestions}
								answeringDisabled={!canParticipate ||
									introNarrationPending ||
									seekInteractionsInFlight > 0}
								onskip={timelineBypassEnabled ? handleSkipQuestion : undefined}
								{scrollToQuestionId}
								onselectOption={handleSelectOption}
								{...continuePromptProps}
								onscrollcomplete={clearQuestionScrollTarget}
							/>
						</div>
					{/if}
				{/if}
			</div>
			{#if isDesktopLayout}
				<div class="lecture-chat-col col-span-2 h-full min-h-0 min-w-0">
					{@render chat?.(videoAtEnd)}
				</div>
			{:else if hasMobileChecksPanel || hasMobileChatPanel}
				{#if compactPlayer && !sideBySide}
					<div
						bind:clientHeight={lessonPageHeight}
						inert={!panelClosed}
						class="flex min-h-0 min-w-0 flex-1 flex-col overflow-y-auto bg-white px-3.5 py-3"
					>
						<div class="mt-auto flex flex-col gap-2">
							{#if hasMobileChatPanel}
								<button
									type="button"
									class="flex min-h-13 items-center gap-3 rounded-2xl border border-slate-200 bg-white px-3.5 text-left text-sm text-slate-700 active:bg-sky-50"
									onclick={() => openPanel('chat')}
								>
									<MessageDotsOutline class="size-5 shrink-0 text-slate-500" />
									Ask about this lesson
								</button>
							{/if}
							<button
								type="button"
								class="flex min-h-13 items-center gap-3 rounded-2xl border border-slate-200 bg-white px-3.5 text-left text-sm text-slate-700 active:bg-sky-50"
								onclick={() => openPanel('checks')}
							>
								<QuestionCircleOutline class="size-5 shrink-0 text-slate-500" />
								Learning Checks
							</button>
						</div>
					</div>
				{/if}
				<div
					bind:this={sheetElement}
					class={compactPlayer
						? `oa-sheet absolute right-0 bottom-0 z-20 flex flex-col bg-white ${sideBySide ? 'overflow-hidden rounded-l-2xl border-l border-slate-200' : ''}`
						: 'flex min-h-0 flex-1 flex-col gap-4'}
					class:settling={sheetSettling}
					style={sheetStyle}
					inert={panelClosed}
				>
					{#if compactPlayer && sideBySide && layoutHeight < 240}
						<!-- The keyboard leaves no room for the header. -->
					{:else if compactPlayer}
						<OpenAccessPanelHeader
							panel={activeMobilePanel}
							chatAvailable={hasMobileChatPanel}
							bind:position={panelPosition}
							draggable={!sideBySide}
							onselect={openPanel}
							ondrag={dragSheet}
							ondragend={releaseSheet}
						/>
					{:else if hasMobileChecksPanel && hasMobileChatPanel}
						<div class="shrink-0 rounded-2xl border border-slate-200 bg-slate-50 p-1">
							<div class="grid grid-cols-2 gap-1" role="tablist" aria-label="Lecture panels">
								<button
									type="button"
									role="tab"
									class={mobileSegmentClass('checks')}
									aria-selected={activeMobilePanel === 'checks'}
									onclick={() => (activeMobilePanel = 'checks')}>Learning Checks</button
								>

								<button
									type="button"
									role="tab"
									class={mobileSegmentClass('chat')}
									aria-selected={activeMobilePanel === 'chat'}
									onclick={() => (activeMobilePanel = 'chat')}>Chat</button
								>
							</div>
						</div>
					{/if}
					{#if hasMobileChecksPanel && (!hasMobileChatPanel || activeMobilePanel === 'checks')}
						<div
							class="h-full min-h-0 flex-[0_1_auto] overflow-y-auto oa-mobile:overscroll-contain oa-mobile:pr-[var(--oa-inset-right,0px)] oa-mobile:pb-[var(--oa-inset-bottom,0px)]"
							transition:slide={{
								duration: compactPlayer || prefersReducedMotion.current ? 0 : 250
							}}
						>
							{#if isCompleted && !canParticipate}
								<LectureVideoCompletedView
									{classId}
									{threadId}
									initialInteractions={historyInteractions}
								/>
							{:else}
								<LectureVideoQuestionGallery
									bind:contentHeight={questionContentHeight}
									{allQuestions}
									currentQuestionId={visibleCurrentQuestion?.id ?? null}
									currentQuestion={visibleCurrentQuestion}
									{currentContinuation}
									{sessionState}
									{answeredQuestions}
									answeringDisabled={!canParticipate ||
										introNarrationPending ||
										seekInteractionsInFlight > 0}
									onskip={timelineBypassEnabled ? handleSkipQuestion : undefined}
									{scrollToQuestionId}
									onselectOption={handleSelectOption}
									{...continuePromptProps}
									onscrollcomplete={clearQuestionScrollTarget}
								/>
							{/if}
						</div>
					{/if}
					{#if hasMobileChatPanel && (compactPlayer || !hasMobileChecksPanel || activeMobilePanel === 'chat')}
						<div hidden={compactPlayer && activeMobilePanel === 'checks'} class="min-h-0 flex-1">
							{@render chat?.(videoAtEnd)}
						</div>
					{/if}
				</div>
			{/if}
		</div>
	</div>
{/if}

{#snippet landscapeActions()}
	{#if hasMobileChatPanel}
		<button
			type="button"
			class="flex h-10 items-center gap-2 rounded-full bg-white px-3.5 text-sm font-medium whitespace-nowrap text-slate-700 shadow-md active:bg-sky-50"
			onclick={(event) => {
				event.stopPropagation();
				openPanel('chat');
			}}
		>
			<MessageDotsOutline class="size-5 text-slate-500" />
			Chat
		</button>
	{/if}
	<button
		type="button"
		class="flex h-10 items-center gap-2 rounded-full bg-white px-3.5 text-sm font-medium whitespace-nowrap text-slate-700 shadow-md active:bg-sky-50"
		onclick={(event) => {
			event.stopPropagation();
			openPanel('checks');
		}}
	>
		<QuestionCircleOutline class="size-5 text-slate-500" />
		Learning Checks
	</button>
{/snippet}

<style>
	.oa-sheet.settling {
		transition:
			top 320ms cubic-bezier(0.32, 0.72, 0, 1),
			transform 320ms cubic-bezier(0.32, 0.72, 0, 1);
	}

	.oa-media-settling {
		transition:
			flex-basis 320ms cubic-bezier(0.32, 0.72, 0, 1),
			padding 320ms cubic-bezier(0.32, 0.72, 0, 1);
	}

	@media (prefers-reduced-motion: reduce) {
		.oa-sheet.settling,
		.oa-media-settling {
			transition: none;
		}
	}

	.resizing-questions {
		cursor: row-resize;
		user-select: none;
	}

	.lecture-fullscreen-root:fullscreen {
		/* need to add this back in because it's set by the parent div, which does not
		get full-screened */
		background-color: white;

		/* expands video area when full-screen */
		.lecture-layout {
			max-width: none;
			grid-template-columns: minmax(0, 1fr) 24rem;
		}

		/* reset the grid because we got rid of the other cols after full-screen */
		.lecture-media-col,
		.lecture-chat-col {
			grid-column: span 1 / span 1;
		}
		.lecture-status-banner {
			grid-column: span 2 / span 2;
		}
	}
</style>
