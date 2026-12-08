const CarsView = {
  props: ["api", "user"],
  data() {
    return {
      items: [],
      holds: [],
      err: "",
      msg: "",
      expanded: null,
      busy: false,
      holdForm: { point_id: null, to_glaze_pt: "", reason: "" },
      editForm: { point_id: null, new_glaze_pt: "", pencil: "" },
      promoteReason: {},
    };
  },
  computed: {
    role() { return this.user && this.user.role; },
    isOperator() { return this.role === "operator"; },
    isLead() { return this.role === "lead"; },
    canHold() { return this.role === "operator" || this.role === "lead"; },
  },
  async mounted() { await this.load(); },
  methods: {
    async load() {
      this.err = "";
      try {
        const [cars, holds] = await Promise.all([
          this.api("/api/mes/cars"),
          this.api("/api/mes/recipes/holds"),
        ]);
        this.items = cars.items || [];
        this.holds = holds.items || [];
      } catch (e) { this.err = String(e.message || e); }
    },
    sealClass(c) {
      if (c.seal && c.seal.status === "sealed") return "sealed";
      if (c.seal) return "torn";
      return "none";
    },
    sealText(c) {
      if (c.seal && c.seal.status === "sealed") return "封条已贴·只读";
      if (c.seal) return "封条已撕·已解批";
      return "无封条";
    },
    toggle(c) {
      if (this.expanded === c.car_no) { this.expanded = null; return; }
      this.expanded = c.car_no;
      const first = (c.recipe_points || [])[0];
      this.holdForm = { point_id: first ? first.id : null, to_glaze_pt: "", reason: "" };
      this.editForm = { point_id: first ? first.id : null, new_glaze_pt: "", pencil: (this.user && this.user.username) || "" };
    },
    async submitHold(c) {
      this.err = ""; this.msg = "";
      if (!this.holdForm.point_id || !this.holdForm.to_glaze_pt.trim()) {
        this.err = "请选择釉方点并填写目标釉号"; return;
      }
      this.busy = true;
      try {
        const r = await this.api("/api/mes/recipes/hold", {
          method: "POST",
          body: JSON.stringify({
            car_no: c.car_no,
            point_id: this.holdForm.point_id,
            to_glaze_pt: this.holdForm.to_glaze_pt,
            reason: this.holdForm.reason,
          }),
        });
        this.msg = `改笔已收进影子扣留匣 #${r.item.id}（${r.item.payload_obj.from_glaze_pt} → ${r.item.payload_obj.to_glaze_pt}），正式釉方栏未动。`;
        this.holdForm.to_glaze_pt = ""; this.holdForm.reason = "";
        await this.load();
      } catch (e) { this.err = String(e.message || e); }
      finally { this.busy = false; }
    },
    async submitOfficialEdit(c) {
      this.err = ""; this.msg = "";
      if (!this.editForm.point_id || !this.editForm.new_glaze_pt.trim()) {
        this.err = "请选择釉方点并填写新釉号"; return;
      }
      this.busy = true;
      try {
        const r = await this.api("/api/mes/recipes/edit", {
          method: "POST",
          body: JSON.stringify({
            car_no: c.car_no,
            point_id: this.editForm.point_id,
            new_glaze_pt: this.editForm.new_glaze_pt,
            pencil: this.editForm.pencil || (this.user && this.user.username),
          }),
        });
        this.msg = `甲通道改写成功：正式釉方点已更新为 ${r.point.glaze_pt}（车道胜方 ${r.lane.winner}）。`;
        this.editForm.new_glaze_pt = "";
        await this.load();
      } catch (e) { this.err = String(e.message || e); }
      finally { this.busy = false; }
    },
    async promote(h) {
      this.err = ""; this.msg = "";
      const reason = (this.promoteReason[h.id] || "").trim();
      if (!reason) { this.err = "解批升正必须填写解批原因"; return; }
      this.busy = true;
      try {
        const r = await this.api(`/api/mes/recipes/holds/${h.id}/promote`, {
          method: "POST",
          body: JSON.stringify({ reason }),
        });
        this.msg = `扣留件 #${h.id} 已原子升正：${r.point.glaze_pt}；封条 ${r.seal.seal_no} 已由 ${r.seal.torn_by} 撕除解批。`;
        this.promoteReason[h.id] = "";
        await this.load();
      } catch (e) { this.err = String(e.message || e); }
      finally { this.busy = false; }
    },
    payload(h) { return h.payload_obj || {}; },
  },
  template: `
  <section class="mes-table-wrap" style="border:none;background:transparent">
    <p class="policy-note">主链路 tileglaze-04：窑车结批贴封条后，釉方格只许读。甲通道同事务硬拒改写（正式点零增零改）；乙通道改笔入影子扣留匣，解批条件成立才原子升正；同格并发由互斥车道裁决并留下败方。</p>
    <p class="err" v-if="err">{{ err }}</p>
    <p class="msg-ok" v-if="msg">{{ msg }}</p>
    <div class="mes-table-wrap">
      <table class="mes-data">
        <thead><tr>
          <th>窑车号</th><th>已清扫</th><th>窑压正常</th><th>装车态</th>
          <th>结批封条</th><th>釉方格</th><th>备注</th>
        </tr></thead>
        <tbody>
          <template v-for="c in items" :key="c.car_no">
            <tr class="data-row" @click="toggle(c)">
              <td>{{ c.car_no }}</td>
              <td>{{ c.cleaned ? "是" : "否" }}</td>
              <td>{{ c.pressure_ok ? "是" : "否" }}</td>
              <td>{{ c.load_status }}</td>
              <td><span class="seal-badge" :class="sealClass(c)">{{ sealText(c) }}</span></td>
              <td>
                <span v-for="p in (c.recipe_points || [])" :key="p.id" class="glaze-cell"
                      :class="{ locked: p.sealed || (c.seal && c.seal.status === 'sealed') }">
                  {{ p.glaze_pt }}<span class="lock-tag" v-if="p.sealed || (c.seal && c.seal.status==='sealed')">🔒封</span>
                  &nbsp;
                </span>
                <span v-if="!(c.recipe_points || []).length" style="color:var(--fg-dim)">—</span>
              </td>
              <td>{{ c.sweep_note || "—" }}</td>
            </tr>
            <tr v-if="expanded === c.car_no" class="expanded-row">
              <td colspan="7">
                <div class="detail-panel">
                  <h3>窑车 {{ c.car_no }} · 封条与釉方格（从窑车看封条）</h3>
                  <div class="seal-detail" v-if="c.seal">
                    <div>{{ c.seal.seal_label }}</div>
                    <div>封条号 <strong>{{ c.seal.seal_no }}</strong>｜结批批次 {{ c.seal.run_no || "—" }}｜
                      封条随车釉号 <strong>{{ c.seal.glaze_code || "—" }}</strong>｜贴条人 {{ c.seal.sealed_by }}｜
                      贴条时间 {{ (c.seal.sealed_at || "").slice(0, 19) }}</div>
                    <div v-if="c.seal.status === 'torn'">
                      解批人 {{ c.seal.torn_by }}｜解批时间 {{ (c.seal.torn_at || "").slice(0,19) }}｜原因：{{ c.seal.unseal_reason }}
                    </div>
                  </div>
                  <div class="seal-detail" v-else>
                    该窑车暂无结批封条，釉方格按席位权限维护（淋釉操作可走甲通道直接改写）。
                  </div>

                  <table class="mes-data" style="margin:0.5rem 0">
                    <thead><tr><th>点位ID</th><th>釉方点釉号</th><th>线别</th><th>结批封印</th><th>页面可写</th></tr></thead>
                    <tbody>
                      <tr v-for="p in (c.recipe_points || [])" :key="p.id">
                        <td>{{ p.id }}</td>
                        <td class="glaze-cell" :class="{ locked: p.sealed }">{{ p.glaze_pt }}</td>
                        <td>{{ p.line_code || "—" }}</td>
                        <td>{{ p.sealed ? "已封印" : "未封印" }}</td>
                        <td>{{ c.recipe_editable && isOperator ? "可改（甲通道）" : "只读" }}</td>
                      </tr>
                    </tbody>
                  </table>

                  <p class="readonly-banner" v-if="c.seal && c.seal.status === 'sealed'">
                    封条未撕，釉方格只许读：直接改写将被同事务封条闸拒绝（HTTP 409，正式点零增零改）。
                    发现铅笔字被擦改，请走下方「乙·影子扣留」。
                  </p>

                  <!-- 乙通道：结批后改笔入影子扣留匣 -->
                  <form class="hold-form" v-if="c.seal && c.seal.status === 'sealed' && canHold"
                        @submit.prevent="submitHold(c)">
                    <label>釉方点
                      <select v-model.number="holdForm.point_id">
                        <option v-for="p in (c.recipe_points || [])" :key="p.id" :value="p.id">{{ p.id }} · {{ p.glaze_pt }}</option>
                      </select>
                    </label>
                    <label>改成的色号（只进扣留匣）
                      <input v-model="holdForm.to_glaze_pt" placeholder="如 GZ-Cobalt-09" />
                    </label>
                    <label style="flex:1;min-width:14rem">发现/扣留原因
                      <input v-model="holdForm.reason" placeholder="如 巡检发现铅笔字被擦掉重写" />
                    </label>
                    <button class="mini-btn" type="submit" :disabled="busy">投入影子扣留匣</button>
                  </form>
                  <p class="policy-note" v-else-if="c.seal && c.seal.status === 'sealed'">
                    当前席位（{{ role || "未登录" }}）为只读，不能提交扣留改笔；请切换 glaze01 / kiln01 席位。
                  </p>

                  <!-- 甲通道：未结批开放格，仅淋釉操作可直接改写 -->
                  <form class="hold-form" v-if="(!c.seal || c.seal.status !== 'sealed') && isOperator"
                        @submit.prevent="submitOfficialEdit(c)">
                    <label>釉方点
                      <select v-model.number="editForm.point_id">
                        <option v-for="p in (c.recipe_points || [])" :key="p.id" :value="p.id">{{ p.id }} · {{ p.glaze_pt }}</option>
                      </select>
                    </label>
                    <label>新釉号（甲·同事务）
                      <input v-model="editForm.new_glaze_pt" placeholder="如 GZ-Jade-08" />
                    </label>
                    <label>铅笔/操作人
                      <input v-model="editForm.pencil" :placeholder="(user && user.username) || ''" />
                    </label>
                    <button class="mini-btn" type="submit" :disabled="busy">同事务改写</button>
                  </form>
                  <p class="policy-note" v-else-if="(!c.seal || c.seal.status !== 'sealed')">
                    正式釉方改写限「淋釉操作」席位（glaze01）；窑操班长 kiln01 改格属越权，后端返回 403。
                  </p>
                </div>
              </td>
            </tr>
          </template>
        </tbody>
      </table>
    </div>

    <section class="holds-panel">
      <h3>影子扣留匣 · 釉方改笔（升正前不覆盖正式栏）</h3>
      <div class="mes-table-wrap">
        <table class="mes-data">
          <thead><tr><th>匣号</th><th>窑车</th><th>点位</th><th>原釉号 → 目标</th><th>原因</th><th>提交人</th><th>状态</th><th>解批升正</th></tr></thead>
          <tbody>
            <tr v-for="h in holds" :key="h.id">
              <td>#{{ h.id }}</td>
              <td>{{ payload(h).car_no }}</td>
              <td>{{ payload(h).point_id }}</td>
              <td class="glaze-cell">{{ payload(h).from_glaze_pt }} → <strong>{{ payload(h).to_glaze_pt }}</strong></td>
              <td style="max-width:16rem">{{ payload(h).reason || "—" }}</td>
              <td>{{ payload(h).actor }}<span class="role-chip" :class="payload(h).actor_role">{{ payload(h).actor_role }}</span></td>
              <td>
                <span class="seal-badge" :class="h.promoted ? 'torn' : 'sealed'">
                  {{ h.promoted ? "已原子升正" : "扣留中·未升正" }}
                </span>
              </td>
              <td>
                <div class="promote-row" v-if="!h.promoted && isLead">
                  <input v-model="promoteReason[h.id]" placeholder="解批原因（必填，条件成立才原子升正）" />
                  <button class="mini-btn warn-btn" :disabled="busy" @click="promote(h)">撕封条并升正</button>
                </div>
                <span v-else-if="!h.promoted" style="color:var(--fg-dim);font-size:0.8rem">升正解批仅限窑操班长 kiln01</span>
                <span v-else style="color:var(--accent);font-size:0.8rem">已随解批生效</span>
              </td>
            </tr>
            <tr v-if="!holds.length"><td colspan="8" style="color:var(--fg-dim)">扣留匣为空：尚无结批后的釉方改笔。</td></tr>
          </tbody>
        </table>
      </div>
    </section>
  </section>
  `,
};
