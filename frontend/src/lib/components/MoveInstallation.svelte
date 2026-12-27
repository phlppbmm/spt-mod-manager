<script lang="ts">
	import { onMount, type Snippet } from 'svelte';
	import { SvelteSet } from 'svelte/reactivity';
	import { open } from '@tauri-apps/plugin-dialog';
	import {
		listWaitingMods,
		type MoveMod,
		type PlanMoveResponse,
		type WaitingMods
	} from '$lib/api/client';
	import {
		continueMove,
		dismissMove,
		getMove,
		planFrom,
		refreshModList,
		startMove,
		stopMove,
		subscribeMove,
		type Move,
		type MoveJob,
		type MoveOutcome
	} from '$lib/moveinstallation';
	import { messageOf } from '$lib/newinstallation';
	import { changesMods, getOperations, subscribeOperations } from '$lib/operations';

	interface Props {
		/** The open game folder, which is the new installation. */
		path: string | null;
	}

	let { path }: Props = $props();

	const LEFT_OUT = [
		{ state: 'installed', title: 'Already there' },
		{ state: 'waiting', title: 'Not ported yet' },
		{ state: 'blocked', title: 'Cannot be installed' },
		{ state: 'unlinked', title: 'Not linked' }
	] as const;

	const uid = $props.id();

	let move: Move = $state.raw(getMove());
	let changing = $state(changesMods(getOperations()));
	let source = $state('');
	let picking = $state(false);
	let planning = $state(false);
	let planStep = $state('');
	let error = $state('');
	let planned: { path: string; source: string; plan: PlanMoveResponse; listNote: string } | null =
		$state.raw(null);
	const profiles = new SvelteSet<string>();
	const mods = new SvelteSet<number>();

	let waiting: WaitingMods | null = $state.raw(null);
	let waitingError = $state('');
	let waitingNote = $state('');
	let looking = $state(false);
	// Only the answer to the latest question counts.
	let waitingRound = 0;

	const running = $derived(move.phase === 'running');

	onMount(() => {
		const stopMoves = subscribeMove((value) => (move = value));
		const stopOperations = subscribeOperations((value) => (changing = changesMods(value)));
		return () => {
			stopMoves();
			stopOperations();
		};
	});

	$effect(() => {
		if (path !== null && !running) {
			void loadWaiting(path);
		}
	});

	async function loadWaiting(gameDir: string): Promise<void> {
		const round = ++waitingRound;
		try {
			const answer = await listWaitingMods(gameDir);
			if (round === waitingRound) {
				waiting = answer;
				waitingError = '';
			}
		} catch (cause) {
			if (round === waitingRound) {
				waiting = null;
				waitingError = messageOf(cause);
			}
		}
	}

	async function lookAgain(gameDir: string): Promise<void> {
		looking = true;
		waitingNote = await refreshModList(gameDir);
		await loadWaiting(gameDir);
		looking = false;
	}

	async function pick(): Promise<void> {
		picking = true;
		error = '';
		try {
			const picked = await open({ directory: true, multiple: false });
			if (picked !== null) {
				source = picked;
				planned = null;
			}
		} catch (cause) {
			error = messageOf(cause);
		} finally {
			picking = false;
		}
	}

	async function makePlan(gameDir: string, folder: string): Promise<void> {
		source = folder;
		planned = null;
		error = '';
		planStep = '';
		planning = true;
		try {
			const { plan, listNote } = await planFrom(gameDir, folder, (event) => {
				planStep = event.message;
			});
			profiles.clear();
			mods.clear();
			for (const profile of plan.profiles) {
				if (profile.state === 'ready') {
					profiles.add(profile.profile_id);
				}
			}
			for (const mod of plan.mods) {
				if (mod.state === 'ready' && mod.enabled && mod.forge_id !== null) {
					mods.add(mod.forge_id);
				}
			}
			planned = { path: gameDir, source: folder, plan, listNote };
		} catch (cause) {
			error = messageOf(cause);
		} finally {
			planning = false;
		}
	}

	function toggle<T>(chosen: SvelteSet<T>, item: T): void {
		if (!chosen.delete(item)) {
			chosen.add(item);
		}
	}

	function start(): void {
		if (planned === null) {
			return;
		}
		const { path: gameDir, source: folder, plan } = planned;
		const job: MoveJob = {
			path: gameDir,
			source: folder,
			// An interrupted move can leave a profile looking the same that the next call takes
			// back first. Moving it again changes nothing when it really is the same.
			profiles: plan.profiles
				.filter(({ profile_id, state }) => state === 'same' || profiles.has(profile_id))
				.map(({ profile_id, nickname, state }) => ({
					id: profile_id,
					name: nickname || profile_id,
					replace: state === 'there'
				})),
			mods: plan.mods.flatMap(({ forge_id, names, state, settings }) =>
				state === 'ready' && forge_id !== null && mods.has(forge_id)
					? [{ id: forge_id, name: names.join(', '), changedSettings: settings.length > 0 }]
					: []
			)
		};
		planned = null;
		void startMove(job);
	}

	function profileNames(job: MoveJob, ids: readonly string[]): string[] {
		return ids.map((id) => job.profiles.find((profile) => profile.id === id)?.name ?? id);
	}

	/** The moved mods whose settings the player changed in the old installation. */
	function toSetAgain(job: MoveJob, outcome: MoveOutcome): string[] {
		return job.mods
			.filter(({ id, changedSettings }) => {
				return changedSettings && outcome.mods.some((mod) => mod.forge_id === id);
			})
			.map(({ name }) => name);
	}

	/** Each mod is a call of its own, so the count in its messages is always "1 of 1". */
	function doing(message: string): string {
		return message.replace(/^.* \(1 of 1\): /, '');
	}
</script>

{#snippet group(title: string, children: Snippet)}
	<div class="group" role="group" aria-label={title}>
		<h3>{title}</h3>
		{@render children()}
	</div>
{/snippet}

{#snippet modLine(mod: MoveMod)}
	<strong>{mod.names.join(', ')}</strong>
	<span class="note">{mod.version}</span>
	{#if !mod.enabled}<span class="badge badge-neutral">Switched off</span>{/if}
{/snippet}

{#snippet overview(gameDir: string, plan: PlanMoveResponse, listNote: string)}
	<p>From SPT {plan.source_version || 'of an unknown version'} to SPT {plan.spt_version}</p>

	{#snippet profileList()}
		{#each plan.profiles as profile (profile.file)}
			{#snippet about()}
				<span class="details">
					<span>
						<strong>{profile.nickname || profile.profile_id}</strong>
						<span class="note">Level {profile.level}, {profile.side}</span>
					</span>
					{#if profile.reason !== ''}<span class="note">{profile.reason}</span>{/if}
					{#if profile.state === 'there'}
						<span class="warn-text">
							Ticking this replaces the profile in the new installation. A copy of that one goes
							to the backups folder.
						</span>
					{:else if profile.state === 'same'}
						<span class="note">The new installation has exactly this profile already.</span>
					{/if}
				</span>
			{/snippet}
			{#if profile.state !== 'unreadable'}
				<label>
					<input
						type="checkbox"
						checked={profile.state === 'same' || profiles.has(profile.profile_id)}
						disabled={profile.state === 'same'}
						onchange={() => toggle(profiles, profile.profile_id)}
					/>
					{@render about()}
				</label>
			{:else}
				<div>{@render about()}</div>
			{/if}
		{:else}
			<p class="note">The old installation has no profiles.</p>
		{/each}
		{#if plan.profiles.length > 0}
			<p class="note">To start fresh, take no profile.</p>
		{/if}
	{/snippet}
	{@render group('Profiles', profileList)}

	{@const ready = plan.mods.filter((mod) => mod.state === 'ready')}
	{#if ready.length > 0}
		{#snippet comeAlong()}
			{#each ready as mod (mod.forge_id)}
				{@const id = mod.forge_id ?? 0}
				<label>
					<input type="checkbox" checked={mods.has(id)} onchange={() => toggle(mods, id)} />
					<span class="details">
						<span>{@render modLine(mod)} <span class="note">→ {mod.new_version}</span></span>
						{#if !mod.enabled}
							<span class="note">If you tick it, it is installed switched on.</span>
						{/if}
					</span>
				</label>
			{/each}
		{/snippet}
		{@render group('Come along', comeAlong)}
	{/if}

	{#each LEFT_OUT as { state, title } (state)}
		{@const found = plan.mods.filter((mod) => mod.state === state)}
		{#if found.length > 0}
			{#snippet leftOut()}
				<ul>
					{#each found as mod (mod.names.join())}
						<li>
							{@render modLine(mod)}
							{#if mod.reason !== ''}<div class="note">{mod.reason}</div>{/if}
							{#if state === 'unlinked'}
								<div class="note">
									Link it in the old installation first, then check again.
								</div>
							{/if}
						</li>
					{/each}
				</ul>
			{/snippet}
			{@render group(title, leftOut)}
		{/if}
	{/each}

	{#each [listNote, plan.notice].filter((note) => note !== '') as note (note)}
		<p class="warn-text">{note}</p>
	{/each}
	{#if plan.notes.length > 0}
		{#snippet notes()}
			<ul>
				{#each plan.notes as note, index (index)}<li>{note}</li>{/each}
			</ul>
		{/snippet}
		{@render group('Good to know before you start', notes)}
	{/if}

	<p class="note">
		{profiles.size}
		{profiles.size === 1 ? 'profile' : 'profiles'} and {mods.size}
		{mods.size === 1 ? 'mod' : 'mods'} will be moved to <code>{gameDir}</code>.
	</p>
	<div class="row">
		<button type="button" class="btn-primary" disabled={changing} onclick={start}>
			Start moving
		</button>
		<button type="button" onclick={() => (planned = null)}>Cancel</button>
	</div>
{/snippet}

{#snippet names(list: readonly string[])}
	<ul>
		{#each list as name, index (index)}<li>{name}</li>{/each}
	</ul>
{/snippet}

{#snippet results(job: MoveJob, outcome: MoveOutcome)}
	{@const setAgain = toSetAgain(job, outcome)}
	{#if outcome.profiles.length > 0}
		{#snippet moved()}{@render names(profileNames(job, outcome.profiles))}{/snippet}
		{@render group('Profiles', moved)}
	{/if}
	{#if outcome.profiles_kept.length > 0}
		{#snippet kept()}
			<p class="note">The new installation has these profiles with other content.</p>
			{@render names(profileNames(job, outcome.profiles_kept))}
		{/snippet}
		{@render group('Left alone', kept)}
	{/if}
	{#if outcome.backups.length > 0}
		{#snippet backups()}{@render names(outcome.backups)}{/snippet}
		{@render group('Copies of the replaced profiles', backups)}
	{/if}
	{#if outcome.mods.length > 0}
		{#snippet installed()}
			{@render names(outcome.mods.map((mod) => `${mod.name} ${mod.version}`))}
		{/snippet}
		{@render group('Mods', installed)}
	{/if}
	{#if outcome.failed.length > 0}
		{#snippet failed()}
			<ul>
				{#each outcome.failed as failure (failure.forge_id)}
					<li class="error-text">{failure.name}: {failure.reason}</li>
				{/each}
			</ul>
		{/snippet}
		{@render group('Not installed', failed)}
	{/if}
	{#each outcome.messages as message (message)}
		<p class="note">{message}</p>
	{/each}
	{#if setAgain.length > 0}
		<p>
			{`Set the settings of ${setAgain.join(', ')} again. What you changed is still in ${job.source}.`}
		</p>
	{/if}
{/snippet}

{#snippet stillWaiting(gameDir: string)}
	{#if waitingError !== ''}
		<p class="error-text">{waitingError}</p>
	{:else if waiting !== null && waiting.source}
		{@const { source: folder, source_version, mods: missing, notice } = waiting}
		{#snippet list()}
			{#if missing.length === 0}
				<p class="note">Every mod you used in <code>{folder}</code> is here.</p>
			{:else}
				<p class="note">
					You used these mods in <code>{folder}</code>
					{#if source_version !== ''}(SPT {source_version}){/if} and they are not here yet.
				</p>
				<ul>
					{#each missing as mod (mod.names.join())}
						<li>
							<strong>{mod.names.join(', ')}</strong>
							<span class="note">
								{mod.state === 'ready' ? `Version ${mod.new_version} is ready now.` : mod.reason}
							</span>
						</li>
					{/each}
				</ul>
				{#each [waitingNote, notice].filter((note) => note !== '') as note (note)}
					<p class="warn-text">{note}</p>
				{/each}
				<div class="row">
					<button
						type="button"
						disabled={looking || planning}
						onclick={() => void lookAgain(gameDir)}
					>
						{looking ? 'Looking…' : 'Look again'}
					</button>
					{#if missing.some((mod) => mod.state === 'ready')}
						<button
							type="button"
							disabled={looking || planning}
							onclick={() => {
								dismissMove();
								void makePlan(gameDir, folder);
							}}
						>
							Move what is ready…
						</button>
					{/if}
				</div>
			{/if}
		{/snippet}
		{@render group('Mods still waiting', list)}
	{/if}
{/snippet}

<div class="move">
	{#if move.phase === 'running'}
		{@const { job, step, progress, stopping } = move}
		<p>Moving from <code>{job.source}</code> to <code>{job.path}</code></p>
		<div class="group">
			<p>
				{step === 0
					? 'Launcher settings and profiles'
					: `Mod ${step} of ${job.mods.length}: ${job.mods[step - 1].name}`}
			</p>
			<progress max="100" value={progress?.percent ?? 0} aria-label="Progress of the move"
			></progress>
			<span class="note">
				{progress === null
					? 'Starting…'
					: `${Math.round(progress.percent)}% — ${doing(progress.message)}`}
			</span>
		</div>
		<div class="row">
			<button type="button" disabled={stopping} onclick={stopMove}>
				{stopping ? 'Stopping after this step…' : 'Stop'}
			</button>
		</div>
		<p class="note">
			You can leave this page while sptmod stays open. Stopping takes effect after the current
			step, and what is moved by then stays.
		</p>
	{:else if move.phase === 'done' || move.phase === 'stopped'}
		{@const { job, outcome } = move}
		{#if move.phase === 'done'}
			<p role="status">The move to <code>{job.path}</code> has ended.</p>
		{:else}
			{#if move.message === ''}
				<p role="status">You stopped the move to <code>{job.path}</code>.</p>
			{:else}
				<p class="error-text" role="alert">{move.message}</p>
				<p class="note">The move to <code>{job.path}</code> has stopped.</p>
			{/if}
		{/if}
		{@render results(job, outcome)}
		<div class="row">
			{#if move.phase === 'stopped'}
				<button
					type="button"
					class="btn-primary"
					disabled={changing}
					onclick={() => void continueMove()}
				>
					Continue
				</button>
			{/if}
			<button type="button" onclick={dismissMove}>Close</button>
		</div>
		{#if path !== null}{@render stillWaiting(path)}{/if}
	{:else if path === null}
		<p class="note">No game directory yet. <a href="/">Run the setup</a> first.</p>
	{:else}
		{@const gameDir = path}
		<p class="note">
			Take your profiles and mods from an older SPT installation into the one that is open now. The
			old installation is only read. Both have to be set up in sptmod.
		</p>
		<div class="group">
			<label for="{uid}-source">Folder of the old installation</label>
			<div class="row">
				<input
					id="{uid}-source"
					type="text"
					bind:value={source}
					disabled={planning}
					oninput={() => (planned = null)}
				/>
				<button type="button" disabled={picking || planning} onclick={() => void pick()}>
					Browse…
				</button>
				<button
					type="button"
					disabled={picking || planning || source.trim() === ''}
					onclick={() => void makePlan(gameDir, source.trim())}
				>
					Check what can be moved
				</button>
			</div>
			{#if error !== ''}<p class="error-text" role="alert">{error}</p>{/if}
			{#if planning}
				<p class="note" role="status">{planStep || 'Checking what can be moved…'}</p>
			{/if}
		</div>
		{#if planned !== null}
			{@render overview(planned.path, planned.plan, planned.listNote)}
		{:else}
			{@render stillWaiting(gameDir)}
		{/if}
	{/if}
</div>

<style>
	.move,
	.group,
	.details {
		display: flex;
		flex-direction: column;
		gap: var(--space-2);
		min-width: 0;
	}

	.move {
		gap: var(--space-5);
		overflow-wrap: anywhere;
	}

	.details {
		gap: var(--space-1);
	}

	p,
	ul {
		margin: 0;
	}

	ul {
		padding-left: var(--space-5);
	}

	.row {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: var(--space-2);
	}

	.row input {
		flex: 1;
		min-width: 0;
	}

	label {
		display: flex;
		align-items: flex-start;
		gap: var(--space-2);
	}

	label input {
		flex: none;
	}

	progress {
		width: 100%;
	}
</style>
