<script setup lang="ts">
// "Recipe or not?" in the Writing Recipes guide: a decision tree in HTML and CSS, so it follows the site's theme
// and reads in order for a screen reader.
import { withBase } from 'vitepress'
</script>

<template>
  <figure class="flow" aria-label="Which recipe to write, if any">
    <ul class="tree">
      <li>
        <p class="q">Is the data a layer of an ArcGIS FeatureServer or MapServer?</p>
        <ul>
          <li>
            <span class="edge">Yes</span>
            <p class="q">Should everyone get it as a named function, with described columns and a nightly test?</p>
            <ul>
              <li>
                <span class="edge">No</span>
                <div class="out arcgis">
                  <strong>Write nothing</strong>
                  <code>FROM opendata_arcgis('…/FeatureServer/0')</code>
                  <span>reads it today. Open data services are in <a :href="withBase('/catalog')">the catalog</a> already, found by <code>opendata_search</code>.</span>
                </div>
              </li>
              <li>
                <span class="edge">Yes</span>
                <div class="out recipe">
                  <strong>Generate a recipe</strong>
                  <code>uv run opendata arcgis add &lt;url&gt;</code>
                  <span>writes it from the service's layers. <a :href="withBase('/guide/arcgis#add-a-service')">ArcGIS Services</a></span>
                </div>
              </li>
            </ul>
          </li>
          <li>
            <span class="edge">No</span>
            <p class="q">Is it files (Parquet, CSV) at https URLs?</p>
            <ul>
              <li>
                <span class="edge">Yes</span>
                <div class="out recipe">
                  <strong>Write a Data Package</strong>
                  <code>datapackage.yaml</code>
                  <span><a href="#a-file-recipe">A file recipe</a></span>
                </div>
              </li>
              <li>
                <span class="edge">No, a JSON API</span>
                <div class="out recipe">
                  <strong>Write an Airbyte manifest</strong>
                  <code>&lt;source&gt;.yaml</code>
                  <span><a href="#an-api-recipe">An API recipe</a></span>
                </div>
              </li>
            </ul>
          </li>
        </ul>
      </li>
    </ul>
  </figure>
</template>

<style scoped>
.flow {
  --line: var(--vp-c-divider);
  --recipe: var(--vp-c-brand-1);
  --recipe-soft: var(--vp-c-brand-soft);
  --arcgis: #1f7a4d;
  --arcgis-soft: rgba(44, 138, 90, 0.12);
  margin: 24px 0 32px;
  font-size: 14.5px;
  line-height: 1.5;
}
:root.dark .flow { --arcgis: #6fcf9b; --arcgis-soft: rgba(111, 207, 155, 0.14); }

/* the tree: each answer hangs off its question by a line, its label on the line */
.tree, .tree ul { list-style: none; margin: 0; padding: 0; }
.tree ul { margin-left: 18px; padding-left: 0; }
.tree li { position: relative; margin: 0; }
.tree ul > li { padding: 14px 0 0 26px; }
.tree ul > li::before {
  /* the vertical line down from the question, and the elbow into this answer */
  content: '';
  position: absolute;
  left: 0;
  top: 0;
  width: 18px;
  height: 34px;
  border-left: 2px solid var(--line);
  border-bottom: 2px solid var(--line);
  border-bottom-left-radius: 8px;
}
.tree ul > li:not(:last-child)::after {
  content: '';
  position: absolute;
  left: 0;
  top: 0;
  bottom: 0;
  border-left: 2px solid var(--line);
}

.edge {
  display: inline-block;
  margin: 0 0 6px;
  font-size: 12px;
  font-weight: 600;
  color: var(--vp-c-text-2);
}
.q {
  margin: 0;
  padding: 10px 14px;
  max-width: 46ch;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--vp-c-bg-soft);
  font-weight: 550;
  color: var(--vp-c-text-1);
}
.out {
  display: grid;
  gap: 4px;
  max-width: 52ch;
  padding: 10px 14px;
  border-left: 3px solid;
  border-radius: 0 8px 8px 0;
}
.out.recipe { border-color: var(--recipe); background: var(--recipe-soft); }
.out.arcgis { border-color: var(--arcgis); background: var(--arcgis-soft); }
.out strong { font-weight: 650; }
.out.recipe strong { color: var(--recipe); }
.out.arcgis strong { color: var(--arcgis); }
.out code { justify-self: start; font-size: 13px; overflow-wrap: anywhere; }
.out span { color: var(--vp-c-text-2); font-size: 13.5px; }

@media (max-width: 640px) {
  .tree ul { margin-left: 8px; }
  .tree ul > li { padding-left: 18px; }
  .tree ul > li::before { width: 12px; }
}
</style>
