const ReclaimView = {
  props: ["api", "user"],
  data() { return { items: [], q: "", err: "" }; },
  methods: {
    async load() {
      this.err = "";
      try {
        const r = await this.api("/api/mes/reclaim?q=" + encodeURIComponent(this.q));
        this.items = r.items || [];
      } catch (e) { this.err = String(e.message || e); }
    },
  },
  async mounted() { await this.load(); },
  template: `
  <section>
    <p class="policy-note">回收釉按回收批号与釉桶号同笔对齐（如 RC-TG-01 / 桶 PAIL-L1-09 / 线别 L1）；
      <strong>釉方改点不改回收桶</strong>：K-08 釉方格的任何结批后改写或影子升正都不会改动回收釉桶号与对齐态。</p>
    <div class="mes-filter-bar">
      <label>桶号/批号<input v-model="q" @keyup.enter="load" /></label>
      <button @click="load">查询回收釉</button>
    </div>
    <p class="err" v-if="err">{{ err }}</p>
    <div class="mes-table-wrap">
    <table class="mes-data">
      <thead><tr><th>回收批号</th><th>桶号</th><th>线别</th><th>湿釉g</th><th>回收g</th><th>已对齐</th></tr></thead>
      <tbody>
        <tr v-for="b in items" :key="b.batch_no">
          <td>{{ b.batch_no }}</td>
          <td class="glaze-cell">{{ b.pail_no }}</td>
          <td>{{ b.line_code }}</td>
          <td>{{ b.wet_g }}</td>
          <td>{{ b.reclaim_g }}</td>
          <td>{{ b.aligned ? "是" : "否" }}</td>
        </tr>
      </tbody>
    </table>
    </div>
  </section>
  `,
};
