<script lang="ts">
	import { errorMessage } from '#lib/errors.ts';
	import { sadToast } from '#lib/toast.ts';
	import {
		ChevronLeftOutline,
		ChevronRightOutline,
		QuestionCircleOutline
	} from 'flowbite-svelte-icons';
	import LectureVideoQuestionCard from './LectureVideoQuestionCard.svelte';

	type GalleryQuestion = { id: number; position: number; questionText: string };
	type QuestionOption = { id: number; option_text: string; post_answer_text?: string | null };
	type AnsweredQuestion = {
		selectedOptionId: number;
		correctOptionId: number | null;
		options: QuestionOption[];
		postAnswerText: string | null;
	};

	let {
		allQuestions = [],
		currentQuestionId = null,
		currentQuestion = null,
		currentContinuation = null,
		sessionState = 'playing',
		answeredQuestions = new Map(),
		answeringDisabled = false,
		showContinue = false,
		continueDisabled = false,
		scrollToQuestionId = null,
		contentHeight = $bindable(0),
		onselectOption,
		oncontinue,
		onskip,
		onscrollcomplete
	}: {
		allQuestions: GalleryQuestion[];
		currentQuestionId: number | null;
		currentQuestion: {
			id: number;
			type: string;
			question_text: string;
			intro_text: string;
			stop_offset_ms: number;
			intro_narration_id: number | null;
			options: QuestionOption[];
		} | null;
		currentContinuation: {
			option_id: number | null;
			correct_option_id: number | null;
			post_answer_text: string | null;
			post_answer_narration_id: number | null;
			resume_offset_ms: number;
			next_question: object | null;
			complete: boolean;
		} | null;
		sessionState: 'playing' | 'awaiting_answer' | 'awaiting_post_answer_resume' | 'completed';
		answeredQuestions: Map<number, AnsweredQuestion>;
		answeringDisabled?: boolean;
		showContinue?: boolean;
		continueDisabled?: boolean;
		scrollToQuestionId: number | null;
		contentHeight?: number;
		onselectOption: (optionId: number) => void | Promise<void>;
		oncontinue?: () => void;
		onskip?: () => void | Promise<void>;
		onscrollcomplete: () => void;
	} = $props();

	let requestedActiveIndex: number = $state(0);
	let submittingQuestionId: number | null = $state(null);
	let submittingOptionId: number | null = $state(null);

	const ANSWER_SUBMISSION_TIMEOUT_MS = 30_000;
	const navigationButtonClass =
		'mt-4 inline-flex shrink-0 items-center justify-center rounded-full p-1.5 text-slate-400 transition-colors hover:bg-slate-100 hover:text-slate-700 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-slate-300 disabled:cursor-not-allowed disabled:opacity-30 disabled:hover:bg-transparent disabled:hover:text-slate-400';
	const dotBaseClass =
		'size-2.5 rounded-full transition-all focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-slate-300';
	let continueCardProps = $derived({ showContinue, continueDisabled, oncontinue });

	let hasCurrentPendingQuestion = $derived(
		sessionState === 'awaiting_answer' || sessionState === 'awaiting_post_answer_resume'
	);
	let sortedQuestions = $derived(
		[...allQuestions]
			.filter((question) => answeredQuestions.has(question.id) || isCurrentQuestion(question.id))
			.sort((a, b) => a.position - b.position)
	);
	let activeIndex = $derived(clampIndex(requestedActiveIndex));
	let activeQuestion = $derived(sortedQuestions[activeIndex] ?? null);
	let activeAnsweredQuestion = $derived(
		activeQuestion ? (answeredQuestions.get(activeQuestion.id) ?? null) : null
	);
	let isCurrentAnswering = $derived(
		activeQuestion?.id === currentQuestionId && sessionState === 'awaiting_answer'
	);
	let isCurrentFeedback = $derived(
		activeQuestion?.id === currentQuestionId && sessionState === 'awaiting_post_answer_resume'
	);
	let atFirstQuestion = $derived(activeIndex === 0);
	let atLastQuestion = $derived(activeIndex >= sortedQuestions.length - 1);
	let answerSubmissionInFlight = $derived(submittingQuestionId !== null);
	let activeSubmittingOptionId = $derived(
		activeQuestion?.id === submittingQuestionId ? submittingOptionId : null
	);

	// Auto-navigate to active question when state changes
	$effect(() => {
		if (hasCurrentPendingQuestion && currentQuestionId != null) {
			const idx = findQuestionIndex(currentQuestionId);
			if (idx !== -1) requestedActiveIndex = idx;
		}
	});

	// Navigate to question from video marker click
	$effect(() => {
		if (scrollToQuestionId == null) return;
		const idx = findQuestionIndex(scrollToQuestionId);
		if (idx !== -1) {
			requestedActiveIndex = idx;
			onscrollcomplete();
		}
	});

	function isCurrentQuestion(questionId: number): boolean {
		return questionId === currentQuestionId && hasCurrentPendingQuestion;
	}

	function findQuestionIndex(questionId: number): number {
		return sortedQuestions.findIndex((question) => question.id === questionId);
	}

	function clampIndex(index: number): number {
		if (sortedQuestions.length === 0) return 0;
		return Math.max(0, Math.min(index, sortedQuestions.length - 1));
	}

	function moveActiveIndex(offset: number) {
		if (answerSubmissionInFlight) return;
		requestedActiveIndex = activeIndex + offset;
	}

	function goToQuestionIndex(index: number) {
		if (answerSubmissionInFlight) return;
		requestedActiveIndex = index;
	}

	async function selectOption(optionId: number) {
		if (!activeQuestion || submittingQuestionId !== null) return;

		const questionId = activeQuestion.id;
		submittingQuestionId = questionId;
		submittingOptionId = optionId;
		try {
			await waitForSubmission(onselectOption(optionId));
		} catch (error) {
			sadToast(
				`Failed to submit answer. Error: ${errorMessage(error, 'Please try again in a moment.')}`
			);
		} finally {
			if (submittingQuestionId === questionId) {
				submittingQuestionId = null;
				submittingOptionId = null;
			}
		}
	}

	async function waitForSubmission(submission: void | Promise<void>): Promise<void> {
		let timeoutId: ReturnType<typeof setTimeout> | undefined;
		try {
			timeoutId = setTimeout(() => {
				sadToast('Still submitting answer. Please wait a moment before trying again.');
			}, ANSWER_SUBMISSION_TIMEOUT_MS);
			await Promise.resolve(submission);
		} finally {
			if (timeoutId) clearTimeout(timeoutId);
		}
	}

	function dotClass(questionId: number, index: number): string {
		const answered = answeredQuestions.get(questionId);
		const isViewed = index === activeIndex;
		const ringClasses = isViewed ? ' ring-2 ring-slate-500 ring-offset-2 ring-offset-white' : '';

		if (isCurrentQuestion(questionId)) {
			return 'bg-blue-500' + ringClasses;
		}

		if (answered) {
			if (answered.correctOptionId == null) {
				return 'bg-slate-400' + ringClasses;
			}
			if (answered.selectedOptionId === answered.correctOptionId) {
				return 'bg-emerald-500' + ringClasses;
			}
			return 'bg-rose-500' + ringClasses;
		}

		return 'bg-slate-200' + ringClasses;
	}
</script>

<div class="flex flex-col gap-4 xl:h-full xl:min-h-0 xl:gap-0">
	<!-- Gallery area -->
	{#if sortedQuestions.length > 0}
		<div class="flex items-start gap-2 sm:gap-3 xl:min-h-0 xl:flex-1">
			<button
				type="button"
				disabled={atFirstQuestion || answerSubmissionInFlight}
				onclick={() => moveActiveIndex(-1)}
				aria-label="Previous question"
				class={navigationButtonClass}
			>
				<ChevronLeftOutline class="size-5" />
			</button>

			<div
				class="min-w-0 flex-1 xl:min-h-0 xl:[scrollbar-width:thin] xl:self-stretch xl:overflow-y-auto"
			>
				<div bind:offsetHeight={contentHeight}>
					{#if activeQuestion}
						{#if activeAnsweredQuestion && !isCurrentFeedback}
							<LectureVideoQuestionCard
								position={activeQuestion.position}
								questionText={activeQuestion.questionText}
								options={activeAnsweredQuestion.options}
								state="answered"
								selectedOptionId={activeAnsweredQuestion.selectedOptionId}
								correctOptionId={activeAnsweredQuestion.correctOptionId}
								postAnswerText={activeAnsweredQuestion.postAnswerText}
								headerTrailing={dots}
							/>
						{:else if isCurrentAnswering && currentQuestion}
							<LectureVideoQuestionCard
								position={activeQuestion.position}
								questionText={activeQuestion.questionText}
								options={currentQuestion.options}
								state="answering"
								selectedOptionId={null}
								correctOptionId={null}
								postAnswerText={null}
								{answeringDisabled}
								submittingOptionId={activeSubmittingOptionId}
								onselectOption={selectOption}
								{onskip}
								headerTrailing={dots}
							/>
						{:else if isCurrentFeedback && currentQuestion && currentContinuation}
							<LectureVideoQuestionCard
								position={activeQuestion.position}
								questionText={activeQuestion.questionText}
								options={currentQuestion.options}
								state="feedback"
								selectedOptionId={currentContinuation.option_id}
								correctOptionId={currentContinuation.correct_option_id}
								postAnswerText={currentContinuation.post_answer_text}
								{...continueCardProps}
								headerTrailing={dots}
							/>
						{/if}
					{/if}
				</div>
			</div>

			<button
				type="button"
				disabled={atLastQuestion || answerSubmissionInFlight}
				onclick={() => moveActiveIndex(1)}
				aria-label="Next question"
				class={navigationButtonClass}
			>
				<ChevronRightOutline class="size-5" />
			</button>
		</div>
	{:else}
		<div class="flex min-h-48 flex-1 items-center justify-center px-4 py-8 xl:min-h-0">
			<div class="flex max-w-sm flex-col items-center text-center">
				<div
					class="mb-3 flex size-12 items-center justify-center rounded-full border border-slate-200 bg-slate-50 text-slate-400"
				>
					<QuestionCircleOutline class="size-6" />
				</div>
				<h2 class="text-sm font-semibold text-slate-900">No learning checks yet</h2>
				<p class="mt-1 max-w-72 text-sm text-slate-500">
					Learning checks will appear here as you reach them in the lecture.
				</p>
			</div>
		</div>
	{/if}
</div>

{#snippet dots()}
	{#if sortedQuestions.length > 1}
		<div class="flex shrink-0 items-center gap-1.5 pt-1">
			{#each sortedQuestions as question, index (question.id)}
				<button
					type="button"
					disabled={answerSubmissionInFlight}
					onclick={() => goToQuestionIndex(index)}
					class="{dotBaseClass} {dotClass(question.id, index)}"
					aria-label="Go to question {question.position}"
				></button>
			{/each}
		</div>
	{/if}
{/snippet}
