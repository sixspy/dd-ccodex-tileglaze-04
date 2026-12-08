const BoothsView = {
  props: ["api", "user"],
  data() { return { items: [], err: "" }; },
  async mounted() {
    try {
      const r = await this.api("/api/mes/booths");
      this.items = r.items || [];
    } catch (e) { this.err = String(e.message || e); }
  },
  template: `
  <section>
    <p class="policy-note">喷釉位只承接喷枪对中与占用（双请求抢位走 booth 车道），<strong>不承接釉方改点</strong>：
      K-08 结批后的釉方改写/扣留升正都不会写入喷釉位，SP-02 的对中与占用保持原值。</p>
    <p class="err" v-if="err">{{ err }}</p>
    <section class="mes-table-wrap">
    <table class="mes-data">
      <thead><tr><th>喷釉位</th><th>喷枪对中</th><th>占用人</th><th>正式位标记</th></tr></thead>
      <tbody>
        <tr v-for="b in items" :key="b.booth_code">
          <td>{{ b.booth_code }}</td>
          <td>{{ b.gun_centered ? "是" : "否" }}</td>
          <td>{{ b.holder || "—" }}</td>
          <td>{{ b.formal ? "正式" : "未转正式" }}</td>
        </tr>
      </tbody>
    </table>
    </section>
  </section>
  `,
};
