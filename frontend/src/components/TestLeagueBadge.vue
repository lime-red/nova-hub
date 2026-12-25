<script setup lang="ts">
// A test league's label (#291), wherever a league is offered or reviewed.
// `explain` adds the one line a sysop reads before choosing it.
defineProps<{ explain?: boolean }>()
</script>

<template>
  <span class="test-league">
    <span class="badge badge-warning" title="For testing. It may be reset without notice.">Test</span>
    <small v-if="explain" class="text-muted">For testing. It may be reset without notice.</small>
  </span>
</template>

<style scoped>
.test-league {
  display: inline-flex;
  align-items: baseline;
  gap: 0.4rem;
  margin-left: 0.4rem;
}
</style>
