const LoginView = {
  props: ["api"],
  data() { return { username: "glaze01", password: "glaze01", err: "" }; },
  methods: {
    fill(u, p) { this.username = u; this.password = p; this.err = ""; },
    async submit() {
      this.err = "";
      try {
        const r = await this.api("/api/login", {
          method: "POST",
          body: JSON.stringify({ username: this.username, password: this.password }),
        });
        this.$emit("logged-in", r);
      } catch (e) { this.err = String(e.message || e); }
    },
  },
  template: `
  <section class="login-card">
    <h2>施釉线席位登录</h2>
    <label>工号<input v-model="username" @keyup.enter="submit" /></label>
    <label>口令<input v-model="password" type="password" @keyup.enter="submit" /></label>
    <button @click="submit">进入 MES</button>
    <div class="seat-quick">
      <button type="button" @click="fill('glaze01','glaze01')">淋釉甲班 glaze01<br />（可改未结批格）</button>
      <button type="button" @click="fill('kiln01','kiln01')">窑操班长 kiln01<br />（结批/解批，改格越权）</button>
      <button type="button" @click="fill('view01','view01')">只读质检 view01<br />（只许读）</button>
    </div>
    <p class="err" v-if="err">{{ err }}</p>
    <p class="policy-note" style="margin-top:0.9rem">tileglaze-04 核查：用 kiln01 登录后到「窑车」页直接改 K-08 釉方格应被 403 拒绝；其改笔只能进影子扣留匣，解批升正也仅班长可执行。</p>
  </section>
  `,
};
