<script lang="ts">
	import { adoptMod, type ManualMod } from '$lib/api/client';

	interface Props {
		path: string;
		mods: ManualMod[];
		locked: boolean;
		onbusy: (busy: boolean) => void;
		onadopted: (target: string) => void;
	}

	let { path, mods, locked, onbusy, onadopted }: Props = $props();

	let adopting: string | null = $state(null);
	let failure: { target: string; message: string } | null = $state(null);

	async function adopt(target: string): Promise<void> {
		adopting = target;
		failure = null;
		onbusy(true);
		try {
			await adoptMod(path, target);
			onadopted(target);
		} catch (cause) {
			failure = { target, message: cause instanceof Error ? cause.message : String(cause) };
		} finally {
			adopting = null;
			onbusy(false);
		}
	}
</script>

<section>
	<h2>Not managed yet</h2>
	<p class="muted">
		These mods are in the folder, but sptmod does not manage them. Adopt them to track, update
		and remove them here.
	</p>
	<ul class="panel">
		{#each mods as mod (mod.path)}
			<li class="panel-row">
				<div class="entry">
					<span>{mod.path}</span>
					{#if failure?.target === mod.path}
						<span class="error-text">{failure.message}</span>
					{/if}
				</div>
				<button
					type="button"
					class="btn-sm"
					aria-label={`Adopt ${mod.path}`}
					disabled={locked || adopting !== null}
					onclick={() => void adopt(mod.path)}
				>
					{adopting === mod.path ? 'Adopting…' : 'Adopt'}
				</button>
			</li>
		{/each}
	</ul>
</section>

<style>
	section {
		display: flex;
		flex-direction: column;
		gap: var(--space-2);
		margin-bottom: var(--space-4);
	}

	h2,
	p {
		margin: 0;
	}

	ul {
		list-style: none;
		padding: 0;
		margin: 0;
		max-height: 30vh;
		overflow: auto;
	}

	li {
		display: flex;
		align-items: center;
		justify-content: space-between;
		gap: var(--space-3);
		padding: var(--space-2) var(--space-3);
	}

	.entry {
		display: flex;
		flex-direction: column;
		min-width: 0;
		overflow-wrap: anywhere;
	}
</style>
