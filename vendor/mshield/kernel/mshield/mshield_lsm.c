// SPDX-License-Identifier: GPL-2.0-only
/*
 * MShield: experimental Linux Security Module for MuliOS.
 *
 * Scope:
 *   - ptrace attach / PTRACE_TRACEME policy
 *   - optional ptrace-style read access policy (procfs and process memory
 *     access checks that use PTRACE_MODE_READ)
 *
 * This is a narrow LSM, not a general-purpose MAC policy engine.
 */
#include <linux/capability.h>
#include <linux/cred.h>
#include <linux/errno.h>
#include <linux/init.h>
#include <linux/kernel.h>
#include <linux/lsm_hooks.h>
#include <linux/ptrace.h>
#include <linux/ratelimit.h>
#include <linux/sched.h>
#include <linux/user_namespace.h>
#include <uapi/linux/lsm.h>
#include "mshield_policy.h"

#define MSHIELD_SCOPE_OFF          0
#define MSHIELD_SCOPE_DESCENDANTS  1
#define MSHIELD_SCOPE_CAPABILITY   2
#define MSHIELD_SCOPE_DENY_ALL     3

static int mshield_ptrace_scope = MSHIELD_DEFAULT_PTRACE_SCOPE;
static int mshield_read_scope = MSHIELD_DEFAULT_READ_SCOPE;

static int __init mshield_parse_scope(char *value, int *scope, int minimum,
                                      const char *parameter)
{
        int parsed;

        if (kstrtoint(value, 0, &parsed) || parsed < MSHIELD_SCOPE_OFF ||
            parsed > MSHIELD_SCOPE_DENY_ALL) {
                pr_err("MShield: invalid %s; expected 0 to 3\n", parameter);
                return 0;
        }

        if (parsed < minimum) {
                pr_warn("MShield: ignoring %s=%d below compiled policy floor %d\n",
                        parameter, parsed, minimum);
                return 0;
        }

        WRITE_ONCE(*scope, parsed);
        return 0;
}

static int __init mshield_parse_ptrace_scope(char *value)
{
        return mshield_parse_scope(value, &mshield_ptrace_scope,
                                   MSHIELD_DEFAULT_PTRACE_SCOPE,
                                   "ptrace_scope");
}
early_param("mshield.ptrace_scope", mshield_parse_ptrace_scope);

static int __init mshield_parse_read_scope(char *value)
{
        return mshield_parse_scope(value, &mshield_read_scope,
                                   MSHIELD_DEFAULT_READ_SCOPE, "read_scope");
}
early_param("mshield.read_scope", mshield_parse_read_scope);

/*
 * Walk the target process's real-parent chain under RCU. Normalize threads
 * to their group leaders so policy is process-based rather than thread-based.
 */
static bool mshield_is_descendant(struct task_struct *parent,
                                  struct task_struct *child)
{
        bool found = false;

        if (!parent || !child)
                return false;

        rcu_read_lock();
        if (!thread_group_leader(parent))
                parent = rcu_dereference(parent->group_leader);

        while (child && child->pid > 0) {
                if (!thread_group_leader(child))
                        child = rcu_dereference(child->group_leader);
                if (!child)
                        break;
                if (child == parent) {
                        found = true;
                        break;
                }
                child = rcu_dereference(child->real_parent);
        }
        rcu_read_unlock();
        return found;
}

/*
 * ns_capable() evaluates the current task's credentials against the target's
 * user namespace. Hold a reference to the target credentials instead of
 * keeping an RCU read-side critical section open across the capability check.
 */
static bool mshield_has_ptrace_capability(struct task_struct *target)
{
        const struct cred *target_cred;
        bool allowed;

        target_cred = get_task_cred(target);
        if (!target_cred)
                return false;

        allowed = ns_capable(target_cred->user_ns, CAP_SYS_PTRACE);
        put_cred(target_cred);
        return allowed;
}

static bool mshield_scope_allows(struct task_struct *target, int scope)
{
        switch (scope) {
        case MSHIELD_SCOPE_OFF:
                return true;
        case MSHIELD_SCOPE_DESCENDANTS:
                return mshield_is_descendant(current, target) ||
                       mshield_has_ptrace_capability(target);
        case MSHIELD_SCOPE_CAPABILITY:
                return mshield_has_ptrace_capability(target);
        case MSHIELD_SCOPE_DENY_ALL:
        default:
                return false;
        }
}

static int mshield_deny_ptrace(struct task_struct *target,
                               const char *operation, int scope)
{
        pr_warn_ratelimited("MShield: denied %s tracer=%d target=%d scope=%d\n",
                            operation, task_pid_nr(current),
                            task_pid_nr(target), scope);
        return -EPERM;
}

static int mshield_ptrace_access_check(struct task_struct *child,
                                       unsigned int mode)
{
        int scope;
        const char *operation;

        if (mode & PTRACE_MODE_ATTACH) {
                scope = READ_ONCE(mshield_ptrace_scope);
                operation = "ptrace attach";
        } else if (mode & PTRACE_MODE_READ) {
                scope = READ_ONCE(mshield_read_scope);
                /* The common compatibility mode needs no further policy work. */
                if (likely(scope == MSHIELD_SCOPE_OFF))
                        return 0;
                operation = "ptrace read";
        } else {
                /* Unknown access modes are left to the core ptrace checks. */
                return 0;
        }

        if (mshield_scope_allows(child, scope))
                return 0;

        return mshield_deny_ptrace(child, operation, scope);
}

static int mshield_ptrace_traceme(struct task_struct *parent)
{
        int scope = READ_ONCE(mshield_ptrace_scope);

        switch (scope) {
        case MSHIELD_SCOPE_OFF:
        case MSHIELD_SCOPE_DESCENDANTS:
                /* The requested tracer is the caller's parent. */
                return 0;
        case MSHIELD_SCOPE_CAPABILITY:
                if (has_ns_capability(parent, current_user_ns(),
                                      CAP_SYS_PTRACE))
                        return 0;
                break;
        case MSHIELD_SCOPE_DENY_ALL:
        default:
                break;
        }
        return mshield_deny_ptrace(current, "PTRACE_TRACEME", scope);
}

static const struct lsm_id mshield_lsmid = {
        .name = "mshield",
        /* Private LSM: no upstream identifier is assigned yet. */
        .id = LSM_ID_UNDEF,
};

static struct security_hook_list mshield_hooks[] __ro_after_init = {
        LSM_HOOK_INIT(ptrace_access_check, mshield_ptrace_access_check),
        LSM_HOOK_INIT(ptrace_traceme, mshield_ptrace_traceme),
};

static int __init mshield_init(void)
{
        security_add_hooks(mshield_hooks, ARRAY_SIZE(mshield_hooks),
                           &mshield_lsmid);
        pr_info("MShield: initialized\n");
        pr_info("MShield: compiled policy floor ptrace_scope=%d read_scope=%d\n",
                MSHIELD_DEFAULT_PTRACE_SCOPE, MSHIELD_DEFAULT_READ_SCOPE);
        pr_info("MShield: effective ptrace_scope=%d read_scope=%d\n",
                READ_ONCE(mshield_ptrace_scope),
                READ_ONCE(mshield_read_scope));
        return 0;
}

DEFINE_LSM(mshield) = {
        .id = &mshield_lsmid,
        .init = mshield_init,
};
